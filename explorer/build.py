"""Bundle audited numbers, local type and Natural Earth outlines, with no requests."""
import base64
import json
from pathlib import Path
from analysis.inputs import ROOT, GEO
from charts import chart_data


def render(data, path):
    if not data['frozen']:
        raise ValueError('Narrative text applies only to the frozen study.')
    template = (ROOT/'explorer/atlas.html').read_text(encoding='utf8')
    assets = ROOT/'assets'
    fonts = []
    for file, family, weight in [('DMSans_400Regular','DM',400), ('DMSans_700Bold','DM',700),
                                  ('DMMono_400Regular','Mono',400), ('SpaceGrotesk_700Bold','Space',700)]:
        code = base64.b64encode((assets/(file+'.ttf')).read_bytes()).decode()
        fonts.append(f"@font-face{{font-family:{family};font-weight:{weight};src:url(data:font/ttf;base64,{code})}}")
    licence = '\n'.join(p.read_text() for p in sorted(assets.glob('*.txt')))
    for key, value in [('FONTS', '\n'.join(fonts)), ('LICENCE', licence),
                       ('INPUT', json.dumps(dict(data, geo=GEO, charts=chart_data(data, GEO)), separators=(',', ':')).replace('<', r'\u003c'))]:
        template = template.replace('%%'+key+'%%', value)
    Path(path).write_text(template, encoding='utf8')

