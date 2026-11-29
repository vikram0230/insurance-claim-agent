"""Human-readable claim report (HTML), generated from claim_packet.json.

Every line links to its evidence: the saved keyframe it was seen in (with a crop of the
spine for books) and the price source with its retrieval date. Nothing is computed here
that is not already in the packet; totals are the packet's code-computed totals.

    uv run python -m claimagent.report <sweep_id>
"""

from __future__ import annotations

import html
import json
import sys
from pathlib import Path

from PIL import Image

from claimagent.capture.store import FrameRecord


def _e(x) -> str:
    return html.escape("" if x is None else str(x))


def _money(v, cur) -> str:
    return "—" if v is None else f"{v:,.2f} {cur}"


def _upright(sd: Path, frame_ref: str) -> Image.Image:
    meta_p = sd / frame_ref.replace(".jpg", ".json")
    rot = FrameRecord.model_validate_json(meta_p.read_text()).display_rotation_cw if meta_p.exists() else 0
    im = Image.open(sd / frame_ref)
    return im.rotate(-rot, expand=True) if rot else im


def _thumb(sd: Path, frame_ref: str, box_2d: list[int] | None, name: str, size: int) -> str:
    out = sd / "report_assets"
    out.mkdir(exist_ok=True)
    path = out / name
    if not path.exists():
        im = _upright(sd, frame_ref)
        if box_2d:
            W, H = im.size
            y0, x0, y1, x1 = box_2d
            pad_x, pad_y = (x1 - x0) * 0.15, (y1 - y0) * 0.03
            im = im.crop((int(max(0, (x0 - pad_x) / 1000 * W)), int(max(0, (y0 - pad_y) / 1000 * H)),
                          int(min(W, (x1 + pad_x) / 1000 * W)), int(min(H, (y1 + pad_y) / 1000 * H))))
        im.thumbnail((size, size))
        im.convert("RGB").save(path, quality=82)
    return f"report_assets/{name}"


def _src(p: dict, cur: str) -> str:
    if not p or p.get("amount") is None and p.get("low") is None:
        return ""
    conv = ""
    if p.get("converted"):
        conv = (f"<br><span class='tag'>converted from {_e(p.get('original_amount'))} {_e(p.get('original_currency'))}"
                f" @ {_e(p.get('fx_rate'))} ({_e(p.get('fx_date'))})</span>")
    return (f"<a href='{_e(p.get('url'))}' target='_blank' rel='noopener'>{_e(p.get('source'))}</a>"
            f"<br><span class='muted'>retrieved {_e(p.get('retrieved_at'))}</span>{conv}")


CSS = """
:root{--bg:#fbfaf8;--panel:#fff;--ink:#1c1c1a;--muted:#6a6964;--line:#e4e1db;--accent:#1f55c4;--warn:#a4500a;--ok:#2e7a31}
@media (prefers-color-scheme:dark){:root{--bg:#151514;--panel:#1e1e1c;--ink:#ecebe7;--muted:#9b9993;--line:#34332f;--accent:#80a6ff;--warn:#f0a35c;--ok:#7bc47f}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 system-ui,sans-serif}
main{max-width:1180px;margin:0 auto;padding:24px 16px}h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 8px}
.muted{color:var(--muted);font-size:12px}.tag{display:inline-block;font-size:11px;padding:1px 6px;border:1px solid var(--line);border-radius:99px;color:var(--muted)}
.warn{color:var(--warn)}.ok{color:var(--ok)}a{color:var(--accent)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px}.card b{font-size:18px;display:block}
.tw{overflow-x:auto}table{border-collapse:collapse;width:100%;background:var(--panel);border:1px solid var(--line)}
th,td{padding:6px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}th{font-size:12px;color:var(--muted);font-weight:600}
td img{border-radius:4px;display:block;max-height:120px}
"""


def render(sd: Path) -> str:
    p = json.loads((sd / "claim_packet.json").read_text())
    run = json.loads((sd / "pipeline_run.json").read_text()) if (sd / "pipeline_run.json").exists() else {}
    proof = json.loads((sd / "price" / "locale_proof.json").read_text()) if (sd / "price" / "locale_proof.json").exists() else []
    s, r, t, cur = p["sweep"], p["room"], p["totals"], p["sweep"]["currency"]
    review_ids = {x["ref_id"] for x in p["review_queue"]}
    out = [f"<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
           f"<title>Contents Claim Report</title><style>{CSS}</style></head><body><main>",
           f"<h1>Contents claim — home library</h1><div class='muted'>Sweep {_e(s['id'])} · captured {_e(s['captured_at'])} · "
           f"{_e(s.get('device'))} · {_e(s['country'])}/{_e(cur)} · sweep {_e(s.get('duration_s'))} s · "
           + (f"packet ready {_e(s.get('packet_ready_s'))} s after the sweep ended" if s.get("packet_ready_s") is not None
              else "packet rebuilt from saved stage outputs (time to packet not measured on re-runs)") + "</div>",
           "<p class='muted'>Every figure links to its evidence. Prices come from retrieved listings, never from a language model. "
           "Totals are computed in code from the lines below; lines without a sourced price are excluded and listed for review.</p>",
           "<div class='grid'>",
           f"<div class='card'><span class='muted'>Books</span><b>{t['book_count']}</b>{t['books_identified']} identified · {t['books_unidentified']} unidentified</div>",
           f"<div class='card'><span class='muted'>Books replacement</span><b>{_money(t['books_replacement_cost'], cur)}</b>used value {_money(t['books_used_value'], cur)}</div>",
           f"<div class='card'><span class='muted'>Other items replacement</span><b>{t['items_replacement_cost_low']:,.0f}–{t['items_replacement_cost_high']:,.0f} {cur}</b>{len(p['items'])} items</div>",
           f"<div class='card'><span class='muted'>Shelf run</span><b>{t['shelf_run_m']:.2f} m</b>excluded from totals: {t['excluded_from_totals']}</div>",
           "</div>"]
    if r.get("floor_area_m2"):
        out += ["<h2>Room</h2><div class='grid'>",
                f"<div class='card'><span class='muted'>Floor</span><b>{r['floor_area_m2']} m²</b>{_e(r.get('floor_area_ft2'))} ft²</div>",
                f"<div class='card'><span class='muted'>Walls (gross)</span><b>{r['wall_area_m2']} m²</b>{_e(r.get('wall_area_ft2'))} ft²</div>",
                f"<div class='card'><span class='muted'>Shelved wall</span><b>{r['shelved_wall_area_m2']} m²</b>{_e(r.get('shelved_wall_area_ft2'))} ft²</div>",
                f"<div class='card'><span class='muted'>L × W × H</span><b>{r['length_m']} × {r['width_m']} × {r['height_m']} m</b>{_e(r.get('doors'))} door(s), {_e(r.get('windows'))} window(s)</div>",
                "</div>", f"<p class='muted'>{_e(r.get('shape'))}. Scale: {_e(r['scale_method'])}. Confidence {_e(r['confidence'])}.</p>"]
    out.append("<h2>Books</h2><div class='tw'><table><tr><th>Shelf</th><th>Spine</th><th>Status</th><th>Title / author</th>"
               "<th>Spine (cm)</th><th>Replacement</th><th>Used</th><th>Evidence</th></tr>")
    books_j = {b["id"]: b for b in json.loads((sd / "identify" / "books.json").read_text())}
    for b in p["books"]:
        box = books_j.get(b["id"], {}).get("box_2d_upright")
        crop = _thumb(sd, b["frame_ref"], box, f"{b['id']}.jpg", 320)
        st = b["status"] + (" · excluded" if b.get("excluded_from_claim") else "")
        cls = "ok" if b["status"] == "identified" else "warn"
        rc, uv = b.get("replacement_cost") or {}, b.get("used_value") or {}
        out.append(
            f"<tr><td>{_e(b['shelf'])} #{b['position']}</td><td><a href='{_e(b['frame_ref'])}' target='_blank'><img src='{crop}' alt='spine of {_e(b['title'] or 'unidentified book')}'></a></td>"
            f"<td class='{cls}'>{_e(st)}<br><span class='muted'>confidence {_e(b.get('id_confidence'))}</span>{'<br><span class=tag>review</span>' if b['id'] in review_ids else ''}</td>"
            f"<td>{_e(b['title']) or '<span class=muted>(not identified — no title guessed)</span>'}<br><span class='muted'>{_e(b['author'])} {_e(b.get('edition'))}</span></td>"
            f"<td>{_e(b.get('spine_height_cm'))} × {_e(b.get('spine_thickness_cm'))}</td>"
            f"<td>{_money(rc.get('amount'), cur)}<br>{_src(rc, cur)}</td>"
            f"<td>{_money(uv.get('amount'), cur)}<br>{_src(uv, cur)}{'<br><span class=muted>condition: ' + _e(uv.get('condition_assumed')) + '</span>' if uv.get('amount') is not None else ''}</td>"
            f"<td><a href='{_e(b['frame_ref'])}' target='_blank'>{_e(b['frame_ref'])}</a></td></tr>")
    out.append("</table></div><h2>Other contents</h2><div class='tw'><table><tr><th>Item</th><th>Photo</th><th>Status</th>"
               "<th>Size (cm)</th><th>Replacement</th><th>Evidence</th></tr>")
    for i in p["items"]:
        th = _thumb(sd, i["frame_ref"], None, f"{i['id']}.jpg", 240)
        d, pr = i["dimensions_cm"], i["replacement_cost"]
        amount = "—" if pr.get("low") is None else (f"{pr['low']:,.2f} {cur}" if pr["low"] == pr["high"] else f"{pr['low']:,.2f}–{pr['high']:,.2f} {cur}")
        dims = " × ".join(str(d[k]) for k in ("w", "h", "d") if d.get(k) is not None) or "—"
        out.append(f"<tr><td><b>{_e(i['description'])}</b><br><span class='muted'>{_e(i['category'])} {('· ' + _e(i['brand_model'])) if i['brand_model'] else ''}</span></td>"
                   f"<td><a href='{_e(i['frame_ref'])}' target='_blank'><img src='{th}' alt='{_e(i['description'])}'></a></td>"
                   f"<td class='{'ok' if i['status'] in ('priced', 'range') else 'warn'}'>{_e(i['status'])}<br><span class='muted'>confidence {_e(i['confidence'])}</span></td>"
                   f"<td>{dims}<br><span class='muted'>{_e(i.get('dimensions_source'))}</span></td>"
                   f"<td>{amount}<br>{_src(pr, cur)}</td><td><a href='{_e(i['frame_ref'])}' target='_blank'>{_e(i['frame_ref'])}</a></td></tr>")
    out.append("</table></div><h2>Review queue</h2><div class='tw'><table><tr><th>Line</th><th>Reason</th></tr>")
    out += [f"<tr><td>{_e(x['ref_id'])}</td><td>{_e(x['reason'])}</td></tr>" for x in p["review_queue"]]
    out.append("</table></div>")
    if proof:
        c2 = next(k for k in proof[0] if k not in ("id", "title", s["country"]))
        out.append(f"<h2>Locale check — same books priced for {_e(c2)}</h2><div class='tw'><table><tr><th>Book</th>"
                   f"<th>{_e(s['country'])} replacement</th><th>{_e(c2)} replacement</th></tr>")
        for x in proof:
            a, b2 = x[s["country"]], x[c2]
            out.append(f"<tr><td>{_e(x['title'])}</td><td>{_money(a['replacement'], a['currency'])}</td>"
                       f"<td>{_money(b2['replacement'], b2['currency'])}{' <span class=tag>converted</span>' if b2.get('replacement_converted') else ''}</td></tr>")
        out.append("</table></div>")
    if run:
        out.append("<h2>Latency and cost</h2><div class='tw'><table><tr><th>Stage</th><th>Seconds</th></tr>")
        out += [f"<tr><td>{_e(k)}</td><td>{_e(v)}</td></tr>" for k, v in run["stages"].items() if not isinstance(v, dict)]
        c = run["cost"]
        out.append(f"</table></div><p class='muted'>{c['vision_calls']} vision calls, {c['input_tokens']:,} input + {c['output_tokens']:,} output tokens, "
                   f"{c['serp_searches']} price searches{(' · estimated $' + str(c['total_usd'])) if 'total_usd' in c else ''}. {_e(c['note'])}</p>")
    out.append("</main></body></html>")
    return "\n".join(out)


def write_report(sd: Path) -> Path:
    path = sd / "report.html"
    path.write_text(render(sd))
    return path


if __name__ == "__main__":
    from claimagent.config import settings
    print(write_report(settings.sweeps_dir / sys.argv[1]))
