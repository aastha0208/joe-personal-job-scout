"""Optional cover-letter drafting and Word download."""

import json
import re
import zipfile
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree as ET

from pydantic import BaseModel, Field
from werkzeug.utils import secure_filename

from .llm import LLM
from .models import Profile
from .resume import RESUME_TYPES, W, integrity_flags, read_word_text
from .untrusted import UNTRUSTED_NOTE

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_LETTER_CHARS = 15000
WORD_TEMPLATE_TYPES = (".docx", ".dotx")
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
WORD_MIMETYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class CoverLetterDraft(BaseModel):
    letter: str = Field(min_length=1, max_length=MAX_LETTER_CHARS)


def clean_letter(text: str) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", text).strip()


def read_letter_upload(upload) -> tuple[str, str]:
    if upload is None or not upload.filename:
        raise ValueError("Choose a base cover letter to upload.")
    suffix = Path(upload.filename).suffix.lower()
    if suffix not in (*RESUME_TYPES, ".dotx"):
        raise ValueError("Choose a Word (.docx or .dotx), Markdown (.md), or text (.txt) file.")
    data = upload.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("Choose a file under 5 MB.")
    try:
        letter = (
            read_word_text(BytesIO(data), max_xml_bytes=MAX_UPLOAD_BYTES)
            if suffix in WORD_TEMPLATE_TYPES else data.decode("utf-8-sig")
        )
    except (zipfile.BadZipFile, ET.ParseError, KeyError, UnicodeError) as exc:
        raise ValueError("Could not read this file. Choose a Word or UTF-8 text file.") from exc
    letter = clean_letter(letter)
    if not letter or len(letter) > MAX_LETTER_CHARS:
        raise ValueError("Choose a base letter with text and no more than 15,000 characters.")
    name = secure_filename(Path(upload.filename).stem) or "Cover_Letter"
    return name[:100] + suffix, letter


def draft_cover_letter(company: str, title: str, posting: str, base: str, resume: str,
                       profile: Profile, llm: LLM) -> tuple[str, list[str]]:
    system = (
        "Write a concise cover letter for the supplied company and role. Use the base letter for tone and structure. "
        "Use only the confirmed facts and starting résumé as evidence about the candidate. Preserve dates, titles, "
        "and metrics, respect the do-not-claim list, and omit unsupported claims. "
        "Replace any prior target-company references in the base letter. Target about 250–350 words. "
        "Return plain text with blank lines between paragraphs, including a greeting and sign-off.\n\n"
        + UNTRUSTED_NOTE
    )
    facts = [*profile.facts.values(), *profile.clarifications.values()]
    user = json.dumps({"company": company, "role": title, "posting": posting, "base_letter": base,
                       "candidate_name": profile.name, "confirmed_facts": facts,
                       "starting_resume": resume, "do_not_claim": profile.do_not_claim}, ensure_ascii=False)
    letter = clean_letter(llm.structured(system, user, CoverLetterDraft, "cover_letter").letter)
    if not letter:
        raise ValueError("The AI returned an empty letter.")
    return letter, integrity_flags(letter, [resume, *facts], profile.do_not_claim)


def letter_as_word(text: str) -> BytesIO:
    """Package the saved plain text as a letter-sized, editable Word document."""
    root = ET.Element("w:document", {"xmlns:w": W[1:-1]})
    body = ET.SubElement(root, "w:body")
    for line in text.splitlines():
        paragraph = ET.SubElement(body, "w:p")
        paragraph_props = ET.SubElement(paragraph, "w:pPr")
        ET.SubElement(paragraph_props, "w:spacing", {"w:after": "0", "w:line": "276", "w:lineRule": "auto"})
        run = ET.SubElement(paragraph, "w:r")
        run_props = ET.SubElement(run, "w:rPr")
        ET.SubElement(run_props, "w:rFonts", {"w:ascii": "Calibri", "w:hAnsi": "Calibri"})
        ET.SubElement(run_props, "w:sz", {"w:val": "22"})
        ET.SubElement(run, "w:t", {XML_SPACE: "preserve"}).text = line
    section = ET.SubElement(body, "w:sectPr")
    ET.SubElement(section, "w:pgSz", {"w:w": "12240", "w:h": "15840"})
    ET.SubElement(section, "w:pgMar", {
        "w:top": "1440", "w:right": "1440", "w:bottom": "1440", "w:left": "1440",
        "w:header": "720", "w:footer": "720", "w:gutter": "0",
    })
    output = BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as package:
        package.writestr("[Content_Types].xml",
                         '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                         '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                         '<Override PartName="/word/document.xml" ContentType="'
                         'application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                         '</Types>')
        package.writestr("_rels/.rels",
                         '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                         '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
                         'Target="word/document.xml"/></Relationships>')
        package.writestr("word/document.xml", ET.tostring(root, encoding="utf-8", xml_declaration=True))
    output.seek(0)
    return output
