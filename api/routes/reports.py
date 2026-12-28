import html
import json
from fastapi import APIRouter, Request, HTTPException
import fastapi.responses
from fastapi.responses import PlainTextResponse, JSONResponse
from db.session import get_db_session
from db.models.report import Report

router = APIRouter(prefix="/v1", tags=["reports"])

_PDF_CSS = """
@page {
  size: A4;
  margin: 20mm 18mm 20mm 18mm;
  @bottom-right { content: "Page " counter(page) " of " counter(pages); font-size: 9pt; color: #64748b; }
  @bottom-left { content: "Vanta Deep Research Dossier"; font-size: 9pt; color: #64748b; }
}
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; color: #0f172a; line-height: 1.55; font-size: 10.5pt; }
h1 { font-size: 19pt; border-bottom: 2px solid #0f172a; padding-bottom: 6px; margin-top: 0; }
h2 { font-size: 13.5pt; color: #1e293b; margin-top: 20px; border-bottom: 1px solid #e2e8f0; padding-bottom: 3px; }
h3 { font-size: 11.5pt; color: #334155; margin-top: 14px; }
code, pre { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; background: #f1f5f9; border-radius: 4px; }
pre { padding: 10px; overflow-x: auto; font-size: 9pt; }
table { width: 100%; border-collapse: collapse; margin: 12px 0; font-size: 9.5pt; }
th, td { border: 1px solid #cbd5e1; padding: 6px 8px; text-align: left; }
th { background: #f8fafc; font-weight: 600; }
.provenance { margin-top: 28px; page-break-before: auto; border-top: 2px solid #cbd5e1; padding-top: 12px; }
.hash { font-family: ui-monospace, monospace; font-size: 8.5pt; color: #475569; }
"""


def render_report_html(report: Report) -> str:
    """Render styled print-ready HTML including Verified Sources & Provenance Appendix."""
    raw_md = report.content_md or ""
    try:
        import markdown2
        body_html = markdown2.markdown(raw_md, extras=["tables", "fenced-code-blocks", "strike"])
    except ImportError:
        body_html = f"<pre>{html.escape(raw_md)}</pre>"

    citations = []
    if report.content_json:
        try:
            citations = json.loads(report.content_json).get("citations", [])
        except Exception:
            citations = []

    appendix_rows = []
    for i, c in enumerate(citations, 1):
        if not isinstance(c, dict):
            continue
        url = html.escape(str(c.get("url", "")))
        title = html.escape(str(c.get("title", "") or url))
        chash = html.escape(str(c.get("content_hash", "—")))
        appendix_rows.append(
            f'<tr><td>[{i}]</td><td><a href="{url}">{title}</a><br/><small>{url}</small></td>'
            f'<td class="hash">{chash}</td></tr>'
        )

    appendix_html = ""
    if appendix_rows:
        appendix_html = (
            '<section class="provenance">'
            "<h2>Verified Sources &amp; Provenance Appendix</h2>"
            "<table><thead><tr><th>Ref</th><th>Source</th><th>Excerpt Hash</th></tr></thead>"
            f"<tbody>{''.join(appendix_rows)}</tbody></table></section>"
        )

    return (
        "<!doctype html><html><head><meta charset='utf-8'/>"
        f"<style>{_PDF_CSS}</style></head><body>"
        f"{body_html}{appendix_html}</body></html>"
    )


@router.get("/reports/{report_id}/export")
async def export_report(report_id: str, format: str = "md", request: Request = None):
    async with get_db_session() as db:
        report = await db.get(Report, report_id)

    if not report:
        raise HTTPException(status_code=404, detail="Report not found")

    if format == "md":
        return PlainTextResponse(
            content=report.content_md or "",
            media_type="text/markdown",
            headers={"Content-Disposition": f'attachment; filename="report-{report_id}.md"'},
        )
    elif format == "json":
        citations = json.loads(report.content_json).get("citations", []) if report.content_json else []
        return JSONResponse({
            "id": report.id,
            "summary": report.summary,
            "body_md": report.content_md,
            "citations": citations,
        })
    elif format == "pdf":
        try:
            from weasyprint import HTML
            html_content = render_report_html(report)
            pdf_bytes = HTML(string=html_content).write_pdf()
            return fastapi.responses.Response(
                content=pdf_bytes,
                media_type="application/pdf",
                headers={"Content-Disposition": f'attachment; filename="report-{report_id}.pdf"'},
            )
        except ImportError:
            raise HTTPException(status_code=500, detail="PDF generation dependencies are not installed.")
    else:
        raise HTTPException(status_code=400, detail=f"Unsupported format: {format}. Supported: md, json, pdf")
