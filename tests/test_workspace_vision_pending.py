from datetime import date, datetime, timedelta
from io import BytesIO
from PIL import Image

from workspace_ai import Analyzer, ProviderUnavailable
from workspace_calendar import Calendar
from workspace_pending_rules import routine_reminder_only, unsupported_inquiry
from workspace_vision import preview_bytes


def test_reminder_needs_a_real_future_event():
    now = datetime.now()
    reminder = {'text': '记得带身份证。', 'kind': 'text', 'sent_at': int(now.timestamp())}
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    exam = {**reminder, 'text': f'{tomorrow} 参加四级考试'}
    assert routine_reminder_only([reminder])
    assert not routine_reminder_only([reminder, exam])
    assert unsupported_inquiry([{**reminder, 'text': '导员破冰活动什么时候？'}])
    assert not unsupported_inquiry([{**exam, 'text': f'{tomorrow} 考试你参加吗？'}])


def test_vision_preview_upgrades_only_on_request_and_caches(tmp_path):
    original = BytesIO()
    Image.new('RGB', (1830, 900), 'beige').save(original, 'PNG')
    payload = original.getvalue()
    assert preview_bytes(payload)[1][0] == 512
    assert preview_bytes(payload, True)[1][0] == 1536

    class Source:
        def message(self, *_):
            return {'id': 'a', 'version': 1, 'kind': 'image', 'wxid': 'chat'}

        def load(self, row):
            return payload

    class Provider:
        details = []

        def inspect_image(self, part):
            self.details.append(part['image_url']['detail'])
            return '只见桌椅', {'prompt_tokens': 30}, 'test'

    source, provider = Source(), Provider()
    calendar = Calendar(tmp_path / 'data.sqlite')
    analyzer = Analyzer(source, calendar, 'account', provider, source)
    assert analyzer._read_image({'id': 'a', 'quality': 'detail'})['status'] == 'preview_required'
    assert analyzer._read_image({'id': 'a'})['size'][0] == 512
    assert analyzer._read_image({'id': 'a'})['cached']
    assert analyzer._read_image({'id': 'a', 'quality': 'detail'})['size'][0] == 1536
    assert provider.details == ['low', 'high']
    later = Analyzer(source, calendar, 'account', provider, source)
    assert later._read_image({'id': 'a'})['cached']


def test_image_limit_uses_route_and_falls_back_to_local_ocr(tmp_path):
    original = BytesIO()
    Image.new('RGB', (40, 40), 'beige').save(original, 'PNG')

    class Source:
        def message(self, *_):
            return {'id': 'a', 'version': 1, 'kind': 'image', 'wxid': 'chat'}

        def load(self, _):
            return original.getvalue()

    class Limited:
        model = 'limited'

        def inspect_image(self, _):
            raise ProviderUnavailable('limit', code=429)

    class Backup:
        model = 'text-only'
        supports_images = False

    source, primary, backup = Source(), Limited(), Backup()
    analyzer = Analyzer(source, Calendar(tmp_path / 'db.sqlite'), 'account', primary, source)
    analyzer._ocr = lambda _: {'text': '可用的本机 OCR', 'low_confidence': True}
    activity = []
    analyzer.activity = lambda *args: activity.append(args)

    def route(call):
        try:
            return call(primary)
        except ProviderUnavailable as exc:
            assert exc.code == 429
            return call(backup)

    analyzer.route_request = route
    result = analyzer._read_image({'id': 'a'})
    assert analyzer.provider is backup and result['quality'] == 'ocr'
    assert result['uncertain'] and activity[-1][-1] == (False, {'_limited': True})
