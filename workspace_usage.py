"""Usage reporting independent of checkpoint and retry state."""
from contextlib import closing
from math import ceil
import sqlite3
from statistics import median
from time import time


_SCHEMA = """
CREATE TABLE IF NOT EXISTS model_usage (
    account TEXT NOT NULL, run TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
    stage TEXT NOT NULL, retry INTEGER NOT NULL, at INTEGER NOT NULL, reported INTEGER NOT NULL,
    input INTEGER NOT NULL, hit INTEGER NOT NULL, miss INTEGER NOT NULL, output INTEGER NOT NULL,
    low REAL, high REAL
);
CREATE INDEX IF NOT EXISTS model_usage_recent ON model_usage(account, provider, at);
CREATE INDEX IF NOT EXISTS model_usage_day ON model_usage(account, at);
CREATE INDEX IF NOT EXISTS model_usage_run ON model_usage(account, run);
CREATE TABLE IF NOT EXISTS model_timing (
    account TEXT, provider TEXT, model TEXT, at INTEGER, elapsed REAL,
    outcome TEXT, output INTEGER
);
CREATE INDEX IF NOT EXISTS model_timing_day ON model_timing(account, at);
CREATE TABLE IF NOT EXISTS analysis_run_timing (account TEXT, run TEXT PRIMARY KEY, at INTEGER, elapsed REAL);
CREATE TABLE IF NOT EXISTS analysis_measurements (
    account TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL, economy INTEGER NOT NULL,
    review INTEGER NOT NULL, baseline INTEGER NOT NULL, actual INTEGER NOT NULL,
    at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS analysis_measurements_recent
    ON analysis_measurements(account, provider, model, economy, review, at);
CREATE TABLE IF NOT EXISTS analysis_skips (
    account TEXT NOT NULL, id TEXT NOT NULL, version INTEGER NOT NULL, reason TEXT NOT NULL,
    PRIMARY KEY (account, id)
);
CREATE TABLE IF NOT EXISTS analysis_notice_evidence (
    account TEXT NOT NULL, chat TEXT NOT NULL, sender TEXT NOT NULL, id TEXT NOT NULL,
    PRIMARY KEY (account, chat, sender, id)
);
"""
_FIELDS = (
    'requests', 'unreported_requests', 'input_tokens', 'cache_hit_tokens',
    'cache_miss_tokens', 'output_tokens', 'cost_cny_low', 'cost_cny_high'
)
_SUM = ('count(*), sum(1-reported), sum(input), sum(hit), sum(miss), sum(output), '
        'sum(low), sum(high)')


def _total(row):
    result = {key: value or 0 for key, value in zip(_FIELDS[:6], row[:6])}
    result.update({key: round(value, 8) for key, value in zip(_FIELDS[6:], row[6:])
                   if value is not None})
    result['total_tokens'] = result['input_tokens'] + result['output_tokens']
    return result


def input_baseline(length):
    return 32 + ceil(min(6000, length) * 0.8)


class UsageLedger:
    def __init__(self, path):
        self.path = path
        with closing(self._connect()) as db:
            db.executescript(_SCHEMA)

    def _connect(self):
        return sqlite3.connect(self.path, timeout=15)

    def record(self, account, run, provider, model, stage, retry, usage, cost):
        reported = int(any(isinstance(usage.get(key), int)
                           for key in ('prompt_tokens', 'completion_tokens', 'total_tokens')))
        total = max(0, int(usage.get('prompt_tokens') or 0))
        hit = int(usage.get('prompt_cache_hit_tokens') or
                  (usage.get('prompt_tokens_details') or {}).get('cached_tokens') or 0)
        hit = min(total, max(0, hit))
        output = max(0, int(usage.get('completion_tokens') or 0))
        if not total and not output:
            total = max(0, int(usage.get('total_tokens') or 0))
        with closing(self._connect()) as db, db:
            db.execute('INSERT INTO model_usage VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (account, run, provider, model, stage, int(bool(retry)), int(time()), reported,
                        total, hit, total - hit, output, *(cost or (None, None))))

    def summary(self, account, *, run=None, provider=None):
        where, parameters = 'account=?', [account]
        if run is not None:
            where += ' AND run=?'
            parameters.append(run)
        else:
            where += ' AND at>=?'
            parameters.append(int(time()) - 30 * 86400)
        if provider:
            where += ' AND provider=?'
            parameters.append(provider)
        with closing(self._connect()) as db:
            total = _total(db.execute(f'SELECT {_SUM} FROM model_usage WHERE {where}',
                                      parameters).fetchone())
            total['by_stage'] = {row[0]: _total(row[1:]) for row in db.execute(
                f'SELECT stage,{_SUM} FROM model_usage WHERE {where} GROUP BY stage', parameters)}
            total['retry_requests'] = db.execute(
                f'SELECT count(*) FROM model_usage WHERE {where} AND retry=1', parameters).fetchone()[0]
        return total

    def timing(self, account, channel, model, started_seconds, outcome, output=0):
        with closing(self._connect()) as db, db:
            db.execute('INSERT INTO model_timing VALUES(?,?,?,?,?,?,?)',
                       (account, channel, model, int(time()), started_seconds, outcome, output))

    def run_timing(self, account, run, elapsed):
        with closing(self._connect()) as db, db:
            db.execute('INSERT OR REPLACE INTO analysis_run_timing VALUES(?,?,?,?)',
                       (account, run, int(time()), elapsed))

    def daily(self, account, begin, end):
        """Return daily model usage grouped by purpose, plus analysis timing."""
        args = (account, begin, end)
        scope = 'WHERE account=? AND at>=? AND at<?'
        with closing(self._connect()) as db:
            groups = db.execute(f"""SELECT provider, model,
                CASE WHEN stage IN ('assistant','test') THEN stage ELSE 'analysis' END,
                sum(account='' AND stage='assistant'), {_SUM}
                FROM model_usage {self._day_scope(True)}
                GROUP BY 1,2,3""", args)
            models = [(provider.partition(':')[0], model, purpose, unlinked, _total(totals))
                      for provider, model, purpose, unlinked, *totals in groups]
            timing = [(row[0].partition(':')[0], *row[1:]) for row in db.execute(
                f"""SELECT provider,model,sum(elapsed),sum(outcome!='ok'),sum(outcome='limit'),count(*),
                           sum(CASE WHEN outcome='ok' THEN output ELSE 0 END),
                           sum(CASE WHEN outcome='ok' AND output>0 THEN elapsed ELSE 0 END)
                    FROM model_timing {scope} GROUP BY provider,model""", args)]
            wall = db.execute(f'SELECT sum(elapsed) FROM analysis_run_timing {scope}', args).fetchone()[0]
            return models, timing, wall

    @staticmethod
    def _day_scope(include_unlinked_assistant):
        account = "(account=? OR (account='' AND stage='assistant'))" if include_unlinked_assistant else 'account=?'
        return f'WHERE {account} AND at>=? AND at<?'

    def trend(self, account, begin, end, *, include_unlinked_assistant=False):
        with closing(self._connect()) as db:
            return db.execute(
                f"""SELECT date(at+28800,'unixepoch'),provider,model,sum(input+output)
                   FROM model_usage {self._day_scope(include_unlinked_assistant)}
                   GROUP BY 1,2,3""", (account, begin, end)).fetchall()

    def measurement(self, account, provider, model, economy, review, baseline, actual):
        with closing(self._connect()) as db, db:
            db.execute('INSERT INTO analysis_measurements VALUES(?,?,?,?,?,?,?,?)',
                       (account, provider, model, int(economy), int(review), baseline, actual, int(time())))

    def multipliers(self, account, provider, model, economy, review):
        with closing(self._connect()) as db:
            ratios = [float(actual) / baseline for baseline, actual in db.execute(
                """SELECT baseline,actual FROM analysis_measurements
                   WHERE account=? AND provider=? AND model=? AND economy=? AND review=?
                   AND at>=? AND baseline>0 ORDER BY at DESC LIMIT 80""",
                (account, provider, model, int(economy), int(review), int(time()) - 30 * 86400))]
        if len(ratios) < 6:
            return ((0.1, 3.5 if review else 2.5) if economy else
                    (1.4, 6.0 if review else 4.5)), len(ratios)
        middle = median(ratios)
        ratios.sort()
        return (min(middle * .8, ratios[len(ratios) // 5]),
                max(middle * 1.25, ratios[min(len(ratios) - 1, len(ratios) * 4 // 5)])), len(ratios)

    def remembered(self, account, rows):
        keys = list(dict.fromkeys(row['id'] for row in rows))
        if not keys:
            return set()
        placeholders = ','.join('?' for _ in keys)
        with closing(self._connect()) as db:
            return set(db.execute(f'SELECT id,version FROM analysis_skips WHERE account=? AND id IN ({placeholders})',
                                  (account, *keys)))

    def remember(self, account, dropped):
        if dropped:
            with closing(self._connect()) as db, db:
                db.executemany("""INSERT INTO analysis_skips VALUES(?,?,?,?)
                    ON CONFLICT(account,id) DO UPDATE SET version=excluded.version,reason=excluded.reason
                    WHERE excluded.version>=analysis_skips.version""",
                    ((account, *entry) for entry in dropped))


    def notice_senders(self, account, rows):
        chats = list(dict.fromkeys(row.get('wxid') for row in rows if row.get('wxid')))
        if not chats:
            return set()
        markers = ','.join('?' for _ in chats)
        with closing(self._connect()) as db:
            return set(db.execute(
                f"""SELECT chat,sender FROM analysis_notice_evidence WHERE account=? AND chat IN ({markers})
                    GROUP BY chat,sender HAVING count(*)>=3""", (account, *chats)))

    def remember_notices(self, account, rows):
        evidence = [(account, row['wxid'], row.get('sender_id') or row['sender'], row['id'])
                    for row in rows if row.get('wxid') and (row.get('sender_id') or row.get('sender'))
                    and row.get('kind') == 'text' and row.get('role') == 'other']
        if evidence:
            with closing(self._connect()) as db, db:
                db.executemany('INSERT OR IGNORE INTO analysis_notice_evidence VALUES(?,?,?,?)', evidence)
