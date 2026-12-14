"""
Documents in a submission packet, turned into plain text the agent can quote.

  email (.eml or pasted text)      the stdlib email parser: headers + body
  PDF (prior policy, loss run)     pdfplumber, page by page

Every document keeps its pages' start offsets, so a quote found at character
1,234 can be shown as "page 2" and highlighted in place. Only text PDFs are
supported: a scanned PDF has no text layer and is refused with a clear message.

What kind of document it is (email, prior policy, loss run) is decided here,
in code, from words the document itself uses.
"""

import io
import re
from email import policy
from email.parser import BytesParser
from typing import Literal

from pydantic import BaseModel

Kind = Literal["email", "prior_policy", "loss_run", "other"]
KIND_LABELS = {"email": "Email", "prior_policy": "Prior policy", "loss_run": "Loss run", "other": "Document"}


class DocumentError(ValueError):
    """The file can't be read as a submission document (the message says why)."""


class ParsedDocument(BaseModel):
    filename: str
    kind: Kind
    text: str
    page_starts: list[int] = [0]   # character offset where each page begins

    def page_of(self, offset: int) -> int:
        """1-based page number for a character offset."""
        return max(i for i, start in enumerate(self.page_starts) if start <= offset) + 1


def clean(text: str) -> str:
    """Normalise line endings and odd spaces; keep the layout (quotes must match it)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ").replace("\t", "    ")
    text = re.sub(r"[ ]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def read_pdf(data: bytes) -> tuple[str, list[int]]:
    import pdfplumber  # imported here: the web app only needs it when a PDF arrives

    pages, starts, offset = [], [], 0
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for page in pdf.pages:
                page_text = clean(page.extract_text() or "")
                starts.append(offset)
                pages.append(page_text)
                offset += len(page_text) + 2   # the "\n\n" that joins pages
    except Exception as e:
        raise DocumentError("This PDF couldn't be opened.") from e
    text = "\n\n".join(pages)
    if len(text.strip()) < 20:
        raise DocumentError("This PDF has no text layer (a scan?). Only text PDFs are supported.")
    return text, starts


def read_email(data: bytes) -> str:
    message = BytesParser(policy=policy.default).parsebytes(data)
    headers = [f"{h}: {message[h]}" for h in ("From", "To", "Date", "Subject") if message[h]]
    body = message.get_body(preferencelist=("plain",))
    if body is None:
        html = message.get_body(preferencelist=("html",))
        text = re.sub(r"<[^>]+>", " ", html.get_content()) if html else ""
    else:
        text = body.get_content()
    return clean("\n".join(headers) + "\n\n" + text)


def detect_kind(filename: str, text: str) -> Kind:
    head = text[:1500].lower()
    if filename.lower().endswith(".eml") or re.match(r"(from|to|subject|date):", head):
        return "email"   # an email may mention "loss runs attached"; it's still the email
    if "loss run" in head or "loss history" in head or "claims history" in head:
        return "loss_run"
    if "declarations" in head or "policy period" in head:
        return "prior_policy"
    if filename.lower().endswith((".eml", ".txt")) or re.search(r"^(from|subject):", head, re.M):
        return "email"
    return "other"


def parse(filename: str, data: bytes) -> ParsedDocument:
    """Bytes of an uploaded file -> text with page offsets. Raises DocumentError."""
    name = filename.lower()
    if name.endswith(".pdf") or data[:5] == b"%PDF-":
        text, starts = read_pdf(data)
    elif name.endswith(".eml"):
        text, starts = read_email(data), [0]
    elif name.endswith(".txt") or not name.rpartition(".")[1]:
        try:
            text, starts = clean(data.decode("utf-8")), [0]
        except UnicodeDecodeError as e:
            raise DocumentError("This text file isn't UTF-8.") from e
    else:
        raise DocumentError("Upload a PDF, an .eml email or a .txt file.")
    if not text:
        raise DocumentError("This document is empty.")
    return ParsedDocument(filename=filename, kind=detect_kind(filename, text), text=text, page_starts=starts)
