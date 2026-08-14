"""A miniature ASP.NET WebForms listing page used to test the crawler.

It reproduces the parts that make the real site awkward: opaque VIEWSTATE that
must be echoed back, an auto-postback year dropdown, a submit button, a
`__doPostBack` pager, and a download handler that streams a PDF.
"""

from __future__ import annotations

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

ROWS = [
    # (id, year_roc, school, department, subject)
    (1, 114, "國立臺灣大學", "電機工程學研究所", "工程數學(A)"),
    (2, 114, "國立臺灣大學", "電子工程學研究所", "電子學"),
    (3, 114, "國立清華大學", "電子工程研究所", "電子學"),
    (4, 113, "國立臺灣大學", "電信工程學研究所", "工程數學(B)"),
    (5, 113, "國立陽明交通大學", "電子研究所", "電磁學"),
    (6, 112, "國立成功大學", "電機工程學系", "電路學"),
    (7, 111, "國立臺灣聯合大學系統", "電機類", "電子學"),
    (8, 110, "國立清華大學", "電機工程學系", "信號與系統"),
    (9, 109, "國立成功大學", "微電子工程研究所", "半導體元件"),
    (10, 108, "國立臺灣大學", "電機工程學研究所", "電子學"),  # out of year range
    (11, 114, "國立臺灣大學", "法律學研究所", "民法"),  # out of scope
]

PAGE_SIZE = 6


def _minimal_pdf(title: str) -> bytes:
    """A valid one-page PDF with a short ASCII title drawn on it."""
    content = f"BT /F1 24 Tf 72 700 Td ({title}) Tj ET".encode("latin-1", "replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % index + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n" % (len(objects) + 1)
    out += b"0000000000 65535 f \n"
    for offset in offsets[1:]:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)


def _viewstate(payload: dict[str, object]) -> str:
    return base64.b64encode(json.dumps(payload).encode()).decode()


def _read_viewstate(raw: str) -> dict[str, object]:
    try:
        return json.loads(base64.b64decode(raw))
    except Exception:  # noqa: BLE001
        return {}


def render_page(year: str = "", school: str = "", page: int = 1) -> str:
    rows = [r for r in ROWS if not year or str(r[1]) == year]
    if school:
        rows = [r for r in rows if school in r[2]]
    total_pages = max(1, -(-len(rows) // PAGE_SIZE))
    page = min(max(1, page), total_pages)
    window = rows[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]

    years = sorted({str(r[1]) for r in ROWS}, reverse=True)
    schools = sorted({r[2] for r in ROWS})

    year_options = "".join(
        f'<option value="y{y}"{" selected" if y == year else ""}>{y}學年度</option>'
        for y in years
    )
    school_options = "".join(
        f'<option value="s{i}"{" selected" if s == school else ""}>{s}</option>'
        for i, s in enumerate(schools)
    )
    body_rows = "".join(
        "<tr>"
        f"<td>{r[0]}</td><td>{r[1]}</td><td>{r[2]}</td><td>{r[3]}</td><td>{r[4]}</td>"
        f'<td><a href="Download.aspx?id={r[0]}">下載</a></td>'
        "</tr>"
        for r in window
    )
    pager = "".join(
        f"<a href=\"javascript:__doPostBack('gvList','Page${p}')\">{p}</a> "
        for p in range(1, total_pages + 1)
    )
    state = _viewstate({"year": year, "school": school, "page": page})

    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>歷屆試題</title></head>
<body><form method="post" action="List.aspx" id="form1">
<input type="hidden" name="__EVENTTARGET" value="">
<input type="hidden" name="__EVENTARGUMENT" value="">
<input type="hidden" name="__VIEWSTATE" value="{state}">
<input type="hidden" name="__VIEWSTATEGENERATOR" value="CA0B0334">
<input type="hidden" name="__EVENTVALIDATION" value="EV{page}">
<select name="ddlYear" onchange="javascript:setTimeout('__doPostBack(\\'ddlYear\\',\\'\\')', 0)">
<option value="">全部年度</option>{year_options}</select>
<select name="ddlSchool"><option value="">全部學校</option>{school_options}</select>
<input type="submit" name="btnQuery" value="查詢">
<table id="gvList">
<tr><th>編號</th><th>年度</th><th>學校</th><th>系所</th><th>科目</th><th>下載</th></tr>
{body_rows}
</table>
<div class="pager">{pager}</div>
</form></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:  # silence test output
        pass

    def _send(self, body: bytes, ctype: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path.endswith("Download.aspx"):
            ident = parse_qs(parsed.query).get("id", ["0"])[0]
            row = next((r for r in ROWS if str(r[0]) == ident), None)
            if row is None:
                self.send_error(404)
                return
            self._send(_minimal_pdf(f"paper {ident}"), "application/pdf")
            return
        if parsed.path.endswith("List.aspx") or parsed.path in {"/", ""}:
            self._send(render_page().encode("utf-8"), "text/html; charset=utf-8")
            return
        self.send_error(404)

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        form = parse_qs(self.rfile.read(length).decode("utf-8"), keep_blank_values=True)

        def one(name: str, default: str = "") -> str:
            return form.get(name, [default])[0]

        if not one("__VIEWSTATE"):
            self.send_error(400, "missing __VIEWSTATE")
            return

        prior = _read_viewstate(one("__VIEWSTATE"))
        year_value = one("ddlYear")
        year = year_value[1:] if year_value.startswith("y") else ""
        school_value = one("ddlSchool")
        schools = sorted({r[2] for r in ROWS})
        school = ""
        if school_value.startswith("s"):
            index = int(school_value[1:])
            if 0 <= index < len(schools):
                school = schools[index]

        page = 1
        target, argument = one("__EVENTTARGET"), one("__EVENTARGUMENT")
        if target == "gvList" and argument.startswith("Page$"):
            page = int(argument.split("$", 1)[1])
            # A pager postback keeps the filters the server already had.
            year = year or str(prior.get("year") or "")
            school = school or str(prior.get("school") or "")

        self._send(render_page(year, school, page).encode("utf-8"), "text/html; charset=utf-8")


class FakeSite:
    def __init__(self) -> None:
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def list_url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}/exam/List.aspx"

    def __enter__(self) -> "FakeSite":
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
