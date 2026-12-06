"""
Group site: the home page with one button per part (C1-C6), plus the navigation
bar and style that every part's page shares.

"""

import html
from pathlib import Path

import yaml

SITE_FILE = Path("docs/parts.yaml")
HOME = Path("docs/index.html")

# Shared look for the home page and every part page.
CSS = """
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;max-width:1100px;margin:0 auto;padding:0 1rem 3rem;color:#1f2328;line-height:1.55}
nav{display:flex;flex-wrap:wrap;gap:.4rem;padding:1rem 0;border-bottom:1px solid #d0d7de;margin-bottom:1.5rem}
nav a,nav span{padding:.35rem .8rem;border:1px solid #d0d7de;border-radius:6px;text-decoration:none;color:#1f2328;font-size:.92rem}
nav a:hover{background:#f6f8fa}
nav .here{background:#1f2328;color:#fff;border-color:#1f2328}
nav .off{color:#8c959f;background:#f6f8fa}
h1{margin:.2rem 0} h2{margin-top:2.2rem;border-bottom:1px solid #d0d7de;padding-bottom:.3rem}
.meta{color:#59636e;font-size:.9rem}
table{border-collapse:collapse;margin:.6rem 0 1rem}
th,td{border:1px solid #d0d7de;padding:.35rem .7rem;text-align:left;font-size:.92rem}
th{background:#f6f8fa}
code,pre{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:.85rem}
pre{background:#f6f8fa;border:1px solid #d0d7de;padding:.8rem;overflow-x:auto;white-space:pre}
details{margin:.4rem 0} summary{cursor:pointer}
.res{color:#1a7f37;font-family:ui-monospace,Consolas,monospace;font-size:.85rem}
.bad{color:#cf222e}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:.8rem;margin:1rem 0}
.card{display:block;border:1px solid #d0d7de;border-radius:8px;padding:.9rem 1rem;text-decoration:none;color:#1f2328}
a.card:hover{border-color:#1f2328}
.card .id{font-size:.8rem;color:#59636e} .card .name{font-weight:600;margin:.15rem 0}
.card .who{font-size:.85rem;color:#59636e} .card .sum{font-size:.85rem;margin-top:.4rem;color:#1a7f37}
.card.off{background:#f6f8fa;color:#8c959f} .card.off .sum{color:#8c959f}
.big{font-size:1.4rem;font-weight:600}
pre.mermaid{background:none;border:none;text-align:center}
.diagram{border:1px solid #d0d7de;padding:.5rem;background:#fff} .diagram svg{width:100%;height:auto}
"""


def esc(text):
    return html.escape(str(text))


def load_site():
    with open(SITE_FILE, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def nav(current, depth=1):
    """Navigation bar. current = 'home' or a part id like 'c2'.
    depth = how many folders below docs/ the page is (0 for the home page)."""
    site = load_site()
    up = "../" * depth
    items = [f"<span class='here'>Home</span>" if current == "home" else f"<a href='{up}index.html'>Home</a>"]
    for p in site["parts"]:
        label = p["id"].upper()
        if p["id"] == current:
            items.append(f"<span class='here'>{label}</span>")
        elif p.get("ready"):
            items.append(f"<a href='{up}{p['id']}/index.html'>{label}</a>")
        else:
            items.append(f"<span class='off' title='coming soon'>{label}</span>")
    return "<nav>" + "".join(items) + "</nav>"


def home_page():
    site = load_site()
    cards = ""
    for p in site["parts"]:
        inner = (f"<div class='id'>{esc(p['id'].upper())}</div><div class='name'>{esc(p['name'])}</div>"
                 f"<div class='who'>{esc(p.get('owner') or 'TBD')}</div>"
                 f"<div class='sum'>{esc(p.get('summary') or 'coming soon')}</div>")
        if p.get("ready"):
            cards += f"<a class='card' href='{p['id']}/index.html'>{inner}</a>"
        else:
            cards += f"<div class='card off'>{inner}</div>"
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(site['title'])}</title><style>{CSS}</style></head><body>
{nav('home', depth=0)}
<h1>{esc(site['title'])}</h1>
<p class="meta">{esc(site['group'])} · <a href="{esc(site['repository'])}">repository</a></p>
<p>{esc(site['about'])}</p>
<h2>Parts</h2>
<div class="cards">{cards}</div>
</body></html>
"""


if __name__ == "__main__":
    HOME.write_text(home_page(), encoding="utf-8", newline="\n")
    print(f"[WROTE] {HOME}")