"""Read referenced files in their original location, with paged text results."""
from contextlib import closing
import csv
from itertools import islice
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from exporters.export_paths import filesystem_path


_SECTION_CHARS = 1700


def _text_sections(path, encoding='utf-8-sig'):
    with path.open(encoding=encoding) as stream:
        while text := stream.read(_SECTION_CHARS):
            yield text


def _text(path):
    with path.open('rb') as stream:
        sample = stream.read(8192)
    if sample.startswith((b'\xff\xfe', b'\xfe\xff')):
        encoding = 'utf-16'
    else:
        try:
            sample.decode('utf-8')
            encoding = 'utf-8-sig'
        except UnicodeDecodeError:
            encoding = 'gb18030'
    if path.suffix.lower() in ('.csv', '.tsv'):
        with path.open(encoding=encoding, errors='replace', newline='') as stream:
            for num, values in enumerate(csv.reader(stream, delimiter='\t' if path.suffix.lower() == '.tsv' else ','), 1):
                yield f'第 {num} 行 | ' + ' | '.join(values)
        return
    yield from _text_sections(path, encoding)


def _xml(archive, name):
    item = archive.getinfo(name)
    if item.file_size > 16 << 20:
        raise ValueError('文档的这一部分太大，无法直接提取文本。')
    with archive.open(item) as stream:
        return ET.parse(stream).getroot()


def _paragraphs(node):
    for para in node.iter():
        if para.tag.rsplit('}', 1)[-1] == 'p':
            text = ''.join(part.text or '' for part in para.iter()
                           if part.tag.rsplit('}', 1)[-1] == 't')
            if text.strip():
                yield text


def _office_xml(path, suffix):
    with ZipFile(path) as book:
        if suffix == '.pptx':
            pattern = re.compile(r'ppt/slides/slide(\d+)\.xml')
            slides = sorted((int(match[1]), filename) for filename in book.namelist()
                            if (match := pattern.fullmatch(filename)))
            for num, filename in slides:
                yield f'幻灯片 {num}\n' + '\n'.join(_paragraphs(_xml(book, filename)))
            return
        root = _xml(book, 'word/document.xml')
        block = ''
        for text in _paragraphs(root):
            if len(block) + len(text) > _SECTION_CHARS and block:
                yield block
                block = ''
            block += text + '\n'
        if block:
            yield block


def _spreadsheet(path):
    from openpyxl import load_workbook
    with closing(load_workbook(path, read_only=True, data_only=True, keep_links=False)) as book:
        for sheet in book:
            for num, row in enumerate(sheet.values, 1):
                items = [str(value) if value is not None else '' for value in row]
                if any(items):
                    yield f'{sheet.title} 第 {num} 行 | ' + ' | '.join(items)


def _pdf(path):
    from pypdf import PdfReader
    with path.open('rb') as stream:
        doc = PdfReader(stream)
        for num, page in enumerate(doc.pages, 1):
            yield f'PDF 第 {num} 页\n' + (page.extract_text() or '此页没有可提取文本。')


def _sections(path):
    suffix = path.suffix.lower()
    if suffix in ('.txt', '.md', '.csv', '.tsv', '.json', '.jsonl', '.log', '.srt'):
        yield from _text(path)
    elif suffix in ('.docx', '.pptx'):
        yield from _office_xml(path, suffix)
    elif suffix in ('.xlsx', '.xlsm'):
        yield from _spreadsheet(path)
    elif suffix == '.pdf':
        yield from _pdf(path)
    else:
        raise ValueError(f'{suffix or "此格式"} 暂无文本提取器。可在依据中打开原文件。')


def _attachment_path(attachment):
    location = attachment.get('source_path') or attachment.get('copied_path')
    if not location or attachment.get('status') not in (None, 'available', 'copied'):
        raise ValueError('原附件暂时不可读，请在微信下载后再同步。')
    path = Path(filesystem_path(location))
    if not path.is_file():
        raise ValueError('原附件已移动或未保留在本机。')
    return path


def unique_roster_line(attachment, identifier, section, quote, class_code):
    path = _attachment_path(attachment)
    if path.suffix.lower() not in ('.xlsx', '.xlsm', '.csv', '.tsv'):
        return False
    token = re.compile(r'(?<![a-z0-9])' + re.escape(identifier) + r'(?![a-z0-9])', re.IGNORECASE)
    code = re.compile(r'(?<![a-z0-9])' + re.escape(class_code) + r'(?![a-z0-9])', re.IGNORECASE)
    found = None
    with closing(_sections(path)) as rows:
        for number, body in enumerate(rows, 1):
            if number > 10000:
                return False
            if token.search(body):
                if found is not None:
                    return False
                found = number == section and quote in body and bool(code.search(quote))
    return found is True


def read_document(attachment, start=1, count=4, query=''):
    path = _attachment_path(attachment)
    start = max(int(start), 1)
    count = min(max(int(count), 1), 8)
    query = str(query).casefold().strip()
    selected = []
    with closing(_sections(path)) as sections:
        for index, body in enumerate(islice(sections, start - 1, None), start):
            match = body.casefold().find(query) if query else 0
            if match >= 0:
                offset = max(0, match - 400)
                selected.append({'section': index, 'text': body[offset:offset + _SECTION_CHARS],
                                 'truncated': len(body) > offset + _SECTION_CHARS})
            if len(selected) >= count or index >= start + 499:
                return {'name': path.name, 'sections': selected, 'next_section': index + 1}
    return {'name': path.name, 'sections': selected, 'next_section': None}
