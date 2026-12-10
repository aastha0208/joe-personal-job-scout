"""Write approved tailoring changes into a copy of the starting Word résumé, and save it as PDF.

Only text changes: fonts, sizes, colours, text boxes, logos and layout stay as they are in the
original. Word keeps each text box twice (a modern copy and a fallback); both are edited.
Bullets keep their two-part formatting: the lead phrase in the original lead's format, the rest
in the original rest's format. A lead marked **like this** in the text is used as is; otherwise
the lead is guessed from the sentence (up to ", by" / " by " / " through " / the first comma).
"""
from __future__ import annotations

import copy
import difflib
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from lxml import etree

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
LEAD_SPLITS = (", by ", " by ", ", through ", " through ", ", using ", ", with ", ", then ", ", driving ",
               ", lifting ", ", cutting ", ", reducing ", ", raising ", ", turning ", "; ")
GROWTH_WARN = 5.0  # % longer than the original box: may not fit


def _norm(s: str) -> str:
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = s.replace("–", "-").replace("—", "-").replace("**", "")
    return re.sub(r"\s+", " ", s).strip().lower()


def _ptext(p) -> str:
    return "".join(t.text or "" for t in p.iter(f"{W}t"))


def _leaf_paragraphs(root):
    """Paragraphs that hold text directly (not wrappers around text boxes)."""
    return [p for p in root.iter(f"{W}p") if p.find(f".//{W}txbxContent") is None and _ptext(p).strip()]


def _text_runs(p):
    return [r for r in p.findall(f"{W}r") if r.find(f"{W}t") is not None and (_ptext(r) or "").strip()]


def _rpr_key(r) -> bytes:
    rpr = r.find(f"{W}rPr")
    return etree.tostring(rpr) if rpr is not None else b""


def split_lead(text: str) -> tuple[str, str]:
    m = re.match(r"\s*\*\*(.+?)\*\*(.*)", text, re.S)
    if m:
        return m.group(1), m.group(2)
    low = text.lower()
    cut = min((low.find(s) for s in LEAD_SPLITS if 20 < low.find(s) < 170), default=-1)
    if cut < 0:
        commas = [m.start() for m in re.finditer(",", text) if 25 < m.start() < 170]
        cut = commas[0] if commas else -1
    if cut < 0:  # no natural break: bold the first eight words
        words = text.split(" ")
        cut = len(" ".join(words[:8])) if len(words) > 12 else -1
    return (text[:cut], text[cut:]) if cut > 0 else (text, "")


def _make_run(rpr_src, text: str):
    r = etree.Element(f"{W}r")
    if rpr_src is not None and rpr_src.find(f"{W}rPr") is not None:
        r.append(copy.deepcopy(rpr_src.find(f"{W}rPr")))
    t = etree.SubElement(r, f"{W}t")
    t.text = text
    t.set(XML_SPACE, "preserve")
    return r


def _set_text(p, text: str, two_part: bool) -> None:
    runs = _text_runs(p)
    first, last = (runs[0], runs[-1]) if runs else (None, None)
    for child in list(p):
        if child.tag in (f"{W}r", f"{W}proofErr", f"{W}bookmarkStart", f"{W}bookmarkEnd"):
            if child.tag == f"{W}r" and child.find(f".//{W}drawing") is not None:
                continue  # never drop an image anchored in this paragraph
            p.remove(child)
    parts = [(first, text.replace("**", ""))]
    if two_part and first is not None and _rpr_key(first) != _rpr_key(last):
        lead, rest = split_lead(text)
        parts = [(first, lead.replace("**", "")), (last, rest.replace("**", ""))]
    for src, s in parts:
        if s:
            p.append(_make_run(src, s))


def _find(paras, line: str, used: set[int]):
    """All copies (modern + fallback) of the paragraph whose text matches `line`."""
    target = _norm(line)
    exact = [i for i, p in enumerate(paras) if i not in used and _norm(_ptext(p)) == target]
    if exact:
        return exact
    scored = [(difflib.SequenceMatcher(None, _norm(_ptext(p)), target).ratio(), i) for i, p in enumerate(paras) if i not in used]
    best = max((s for s, _ in scored), default=0)
    if best < 0.9:
        return []
    text = _norm(_ptext(paras[max(scored)[1]]))
    return [i for i, p in enumerate(paras) if i not in used and _norm(_ptext(p)) == text]


def _lines(change: dict, key: str) -> list[str]:
    s = change[key].strip()
    if change["section"] == "competencies":
        sep = ";" if ";" in s else "\n"
        return [x.strip() for x in s.split(sep) if x.strip()]
    return [x.strip() for x in s.split("\n") if x.strip()]


def _box_label(box) -> str:
    texts = [_ptext(p).strip() for p in _leaf_paragraphs(box)]
    return next((t for t in texts if t), "a text box")[:60]


def _boxes(root):
    """Modern copies of text boxes (the fallback copy mirrors them)."""
    return [b for b in root.iter(f"{W}txbxContent")
            if not any(a.tag.endswith("Fallback") for a in b.iterancestors())]


def apply_changes(src: Path, dest: Path, approved: dict) -> dict:
    """Copy `src` to `dest` with approved changes applied. Returns {"applied": [...], "not_placed": [...], "length_change": float}."""
    with zipfile.ZipFile(src) as z:
        root = etree.fromstring(z.read("word/document.xml"))
    paras = _leaf_paragraphs(root)
    before_len = sum(len(_ptext(p)) for p in paras)
    box_before = [sum(len(_ptext(p)) for p in _leaf_paragraphs(b)) for b in _boxes(root)]
    used: set[int] = set()
    applied, not_placed = [], []

    for ch in approved["changes"]:
        olds = _lines(ch, "before") if ch.get("before") else []
        news = _lines(ch, "after")
        if not olds:
            not_placed.append(f"{ch['location']} (new text, no place to put it)")
            continue
        groups = [_find(paras, line, used) for line in olds]
        if not all(groups):
            not_placed.append(ch["location"])
            continue
        two_part = ch["section"] == "bullet"
        # pad or trim so each old paragraph gets one new line; extra new lines join the last paragraph
        if len(news) > len(olds):
            news = news[: len(olds) - 1] + [" ".join(news[len(olds) - 1:])]
        news = news + [""] * (len(olds) - len(news))
        for idxs, new in zip(groups, news):
            for i in idxs:
                _set_text(paras[i], new, two_part)
                used.add(i)
        applied.append(ch["location"])

    title = (approved.get("headline") or "").strip()
    if title:
        for p in paras:
            if _norm(_ptext(p)) in ("senior product manager", "lead product manager", "product manager",
                                    "principal product manager", "staff product manager", "director of product",
                                    "technical product manager") and _ptext(p).isupper():
                _set_text(p, title.upper(), False)

    after_len = sum(len(_ptext(p)) for p in paras)
    warnings = []
    for b, old in zip(_boxes(root), box_before):
        new = sum(len(_ptext(p)) for p in _leaf_paragraphs(b))
        if old > 200 and (new - old) / old * 100 > GROWTH_WARN:
            warnings.append(f"The box starting “{_box_label(b)}…” is {round((new - old) / old * 100)}% longer than before "
                            "and may not fit. Shorten it (Edit) or check the layout in Word.")
    seen = {}
    for b in _boxes(root):
        for p in _leaf_paragraphs(b):
            t = _norm(_ptext(p))
            if len(t) > 60:
                if t in seen:
                    warnings.append(f"This text now appears twice: “{_ptext(p).strip()[:70]}…”. This usually happens when "
                                    "the draft moved a bullet and one related change was rejected. Accept or edit the "
                                    "change that replaces one copy.")
                seen[t] = True
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "word/document.xml":
                data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            zout.writestr(item, data)
    return {"applied": applied, "not_placed": not_placed, "warnings": warnings,
            "length_change": round((after_len - before_len) / max(before_len, 1) * 100, 1)}


def to_pdf(docx: Path) -> tuple[Path | None, str]:
    """Save a PDF next to the .docx using Word (Windows/macOS) or LibreOffice. Returns (pdf path or None, message)."""
    pdf = docx.with_suffix(".pdf")
    if sys.platform.startswith("win"):
        try:
            import pythoncom
            import win32com.client
            pythoncom.CoInitialize()
            word = win32com.client.DispatchEx("Word.Application")
            word.Visible = False
            word.DisplayAlerts = 0
            try:
                doc = word.Documents.Open(str(docx.resolve()), ReadOnly=True, AddToRecentFiles=False)
                doc.SaveAs2(str(pdf.resolve()), FileFormat=17)  # 17 = PDF
                doc.Close(False)
            finally:
                word.Quit()
                pythoncom.CoUninitialize()
            return pdf, "Saved as PDF with Microsoft Word."
        except ImportError:
            msg = "PDF needs the pywin32 package (pip install pywin32)."
        except Exception as e:  # Word missing, busy, or blocked a dialog
            msg = f"Word couldn't save the PDF ({type(e).__name__}: {e})."
    else:
        msg = ""
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if soffice:
        try:
            subprocess.run([soffice, "--headless", "--convert-to", "pdf", "--outdir", str(docx.parent), str(docx)],
                           check=True, capture_output=True, timeout=180)
            if pdf.exists():
                return pdf, "Saved as PDF with LibreOffice (fonts may differ from Word)."
        except Exception as e:
            msg += f" LibreOffice failed ({type(e).__name__})."
    return None, (msg or "No PDF converter found.") + " Open the Word file and use File › Save As › PDF."
