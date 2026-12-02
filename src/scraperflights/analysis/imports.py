"""Read local tabular data without executing formulas or external workbook links."""
import csv
from datetime import datetime, timedelta
from io import BytesIO, StringIO
import json
import posixpath
from zipfile import ZipFile, BadZipFile
import xml.etree.ElementTree as ET

MAX_ROWS = 20000
MAX_BYTES = 32 * 1024 * 1024
NS = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}


def table_rows(rows):
    rows = iter(rows)
    headers = next(rows, [])
    names = [str(cell or '').strip() or f'column_{i + 1}' for i, cell in enumerate(headers)]
    if len(names) != len(set(names)):
        raise ValueError('La tabla contiene cabeceras duplicadas.')
    result = []
    for row in rows:
        if len(result) >= MAX_ROWS:
            raise ValueError('El límite por tabla es de 20.000 filas.')
        if any(value not in (None, '') for value in row):
            if len(row) > len(names) and any(value not in (None, '') for value in row[len(names):]):
                raise ValueError('Una fila tiene más columnas que la cabecera.')
            result.append(dict(zip(names, list(row) + [None] * max(0, len(names) - len(row)))))
    return result


def xlsx_tables(data):
    try:
        book = ZipFile(BytesIO(data))
        with book:
            if sum(info.file_size for info in book.infolist()) > MAX_BYTES:
                raise ValueError('El Excel descomprimido supera 32 MB.')
            def xml(path):
                return ET.fromstring(book.read(path))
            shared = []
            if 'xl/sharedStrings.xml' in book.namelist():
                for item in xml('xl/sharedStrings.xml').findall('s:si', NS):
                    shared.append(''.join(item.itertext()))
            workbook = xml('xl/workbook.xml')
            properties = workbook.find('s:workbookPr', NS)
            base_date = datetime(1904, 1, 1) if properties is not None and properties.get('date1904') in ('1', 'true') else datetime(1899, 12, 30)
            relations = {r.get('Id'): r.get('Target') for r in xml('xl/_rels/workbook.xml.rels')
                          if r.get('TargetMode') != 'External'}
            result = []
            for sheet in workbook.findall('s:sheets/s:sheet', NS):
                target = relations.get(sheet.get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id'))
                if not target:
                    continue
                path = target.lstrip('/') if target.startswith('/') else posixpath.normpath('xl/' + target)
                values = []
                for row in xml(path).findall('s:sheetData/s:row', NS):
                    cells = {}
                    for cell in row.findall('s:c', NS):
                        ref = cell.get('r', '')
                        letters = ''.join(c for c in ref if c.isalpha()).upper()
                        column = 0
                        for char in letters:
                            column = column * 26 + ord(char) - 64
                        if not 0 < column <= 256:
                            raise ValueError('El Excel admite hasta 256 columnas.')
                        kind = cell.get('t')
                        text = cell.findtext('s:v', default='', namespaces=NS)
                        if kind == 's':
                            index = int(text)
                            if not 0 <= index < len(shared):
                                raise ValueError('Índice de texto XLSX inválido.')
                            value = shared[index]
                        elif kind == 'inlineStr':
                            inline = cell.find('s:is', NS)
                            value = ''.join(inline.itertext()) if inline is not None else ''
                        elif kind == 'b':
                            if text not in ('0','1'):
                                raise ValueError('Booleano XLSX inválido.')
                            value = text == '1'
                        elif kind == 'e':
                            value = None
                        else:
                            value = text
                        if column - 1 in cells:
                            raise ValueError('Celda XLSX repetida en la misma fila.')
                        cells[column - 1] = value
                    values.append([cells.get(i) for i in range(max(cells, default=-1) + 1)])
                    if len(values) > MAX_ROWS + 1:
                        raise ValueError('El límite por hoja es de 20.000 filas.')
                rows = table_rows(values)
                # Date columns are converted during explicit mapping, not guessed from numeric prices.
                result.append({'name': sheet.get('name'), 'rows': rows, 'excel_epoch': base_date.isoformat()})
            return result
    except (BadZipFile, KeyError, ET.ParseError, IndexError) as exc:
        raise ValueError('No se pudo leer este XLSX. Revisa su formato.') from exc


def report_rows(report, depth=0):
    if depth > 8:
        raise ValueError('El informe tiene demasiados niveles de comparaciones.')
    if isinstance(report, dict) and report.get('kind') == 'lodging':
        return []
    def rows(value, label):
        if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
            raise ValueError(label + ': se esperaba una lista de objetos.')
        if len(value) > MAX_ROWS:
            raise ValueError('El archivo supera 20.000 observaciones.')
        return value
    if isinstance(report, list):
        return rows(report, 'Filas')
    if not isinstance(report, dict):
        raise ValueError('El JSON debe contener un informe o una lista de filas.')
    if 'pairs' in report:
        result = []
        profiles = report.get('profiles', {})
        if not isinstance(profiles, dict):
            raise ValueError('Perfiles de comparación inválidos.')
        for pair in rows(report['pairs'], 'Comparaciones'):
            runs = pair.get('runs', {})
            if not isinstance(runs, dict):
                raise ValueError('Consultas de comparación inválidas.')
            for name, run in runs.items():
                for row in report_rows(run, depth + 1):
                    result.append(row | {'profile': json.dumps(profiles.get(name, {}), sort_keys=True)})
                    if len(result) > MAX_ROWS:
                        raise ValueError('El archivo supera 20.000 observaciones.')
        return result
    if 'search' in report and 'sources' in report:
        profile = report['search']
        if not isinstance(profile, dict) or not isinstance(report['sources'], list):
            raise ValueError('Parámetros o fuentes del informe inválidos.')
        observations = report.get('observations')
        if not observations:
            observations = rows(report.get('ranked') or [], 'Ofertas') + rows(report.get('pending') or [], 'Pendientes')
        result = []
        for row in rows(observations, 'Observaciones'):
            warnings = row.get('warnings') or []
            if not isinstance(warnings, list) or not all(isinstance(item, str) for item in warnings):
                raise ValueError('Avisos de la observación inválidos.')
            result.append(profile | row | {'scope': next((w for w in warnings if w.startswith('indicative_')), 'unclassified'),
                'profile': row.get('profile', ''), 'transport_mode': row.get('transport_mode', 'flight'),
                'sandbox': row.get('sandbox', False)})
        return result
    raise ValueError('JSON sin filas o informe reconocible.')


def read_tables(name, data):
    if len(data) > 8 * 1024 * 1024:
        raise ValueError('El archivo supera 8 MB.')
    extension = name.rsplit('.', 1)[-1].lower()
    if extension == 'xlsx':
        return xlsx_tables(data)
    try:
        text = data.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = data.decode('cp1252')
    if extension == 'json':
        try:
            rows = report_rows(json.loads(text))
        except RecursionError as exc:
            raise ValueError('JSON con demasiados niveles.') from exc
        if len(rows) > MAX_ROWS:
            raise ValueError('El archivo supera 20.000 observaciones.')
    elif extension in ('csv', 'tsv', 'txt'):
        delimiter = '\t' if extension == 'tsv' else None
        if delimiter is None:
            try:
                delimiter = csv.Sniffer().sniff(text[:8192], delimiters=',;\t').delimiter
            except csv.Error:
                delimiter = ','
        try:
            rows = table_rows(csv.reader(StringIO(text), delimiter=delimiter))
        except csv.Error as exc:
            raise ValueError('CSV mal formado o con una celda demasiado grande.') from exc
    else:
        raise ValueError('Admite XLSX, CSV, TSV, TXT tabular y JSON. Guarda los XLS antiguos como XLSX.')
    if not all(isinstance(row, dict) for row in rows):
        raise ValueError('Cada observación debe ser un objeto con columnas.')
    return [{'name': name, 'rows': rows}]
