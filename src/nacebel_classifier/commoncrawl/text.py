"""Enterprise numbers, phone numbers, e-mail addresses and name normalisation."""

from __future__ import annotations

import re
import unicodedata


# --- enterprise numbers ----------------------------------------------------------
def mod97_ok(digits: str) -> bool:
    """Check digits: the last two equal 97 - (first eight mod 97)."""
    if len(digits) != 10 or not digits.isdigit():
        return False
    return 97 - int(digits[:8]) % 97 == int(digits[8:])


def to_enterprise(digits: str) -> str:
    """'0200065765' -> '0200.065.765', the notation of the KBO tables."""
    return f"{digits[:4]}.{digits[4:7]}.{digits[7:]}"


def to_establishment(digits: str) -> str:
    """'2000000339' -> '2.000.000.339'."""
    return f"{digits[0]}.{digits[1:4]}.{digits[4:7]}.{digits[7:]}"


# 9 or 10 digits, optionally separated by space, dot or dash, optionally after 'BE'; not
# part of a longer digit run, a URL, an e-mail address or an IBAN.
_NUM_RE = re.compile(
    r"(?<![\w@/.\-])(BE[\s.:\-]{0,2})?(\d(?:[\s.\-]?\d){8,9})(?![\w@/\-]|[.,]\d)",
    re.IGNORECASE,
)
# A label saying that this is an enterprise or VAT number.
_LABEL_RE = re.compile(
    r"(btw|b\.t\.w|tva|t\.v\.a|vat|kbo|bce|ondernemings|onderneming|entreprise|"
    r"enterprise|company\s*(?:no|number|nr)|rpr|rpm|r\.p\.r|r\.p\.m|"
    r"\bo\.?n\.?\b|ond\.?\s*nr|handelsregister|registre|\bnr\.?\s*ent|"
    r"vatid|taxid|\bust)",
    re.IGNORECASE,
)
# A legal form right before the number ("ASBL NR 0452 155 404", "JDCF srl - 1043.977.544").
_FORM_BEFORE_RE = re.compile(
    r"\b(?:bv|bvba|nv|vzw|ivzw|cv|cvba|vof|commv|srl|sprl|sa|asbl|aisbl|sc|scrl|snc|scs)\b"
    r"[\s.\-–:]*(?:n[r°o]\.?|num[eé]ro)?[\s.\-–:]*$", re.IGNORECASE)
# Context of a phone or account number rather than an enterprise number.
_PHONE_CTX_RE = re.compile(r"(tel|gsm|fax|phone|mobile|mobiel|t\s*[:.]|☎|iban|bic|rek)", re.IGNORECASE)
# Web designer or hoster credits: the number then belongs to the supplier.
_CREDIT_RE = re.compile(
    r"(webdesign|web\s*design|website\s+(?:door|by|gemaakt|ontwikkeld|realisatie)|"
    r"site\s+(?:réalisé|realise|créé|cree|par)|réalisation|realisatie|made\s+by|"
    r"designed\s+by|developed\s+by|ontwikkeld\s+door|gemaakt\s+door|powered\s+by|"
    r"hosting|webbureau|agence\s+web|webagency|web\s+agency|conception)",
    re.IGNORECASE,
)


def find_numbers(text: str) -> list[dict]:
    """Candidate enterprise numbers in a text, each with its context.

    Only numbers with a valid mod-97 check. Nine-digit numbers (the old VAT notation)
    get a leading 0, but are accepted only with a label or a 'BE' prefix.
    """
    out = []
    for m in _NUM_RE.finditer(text):
        be_prefix = m.group(1) is not None
        digits = re.sub(r"\D", "", m.group(2))
        short = len(digits) == 9
        if short:
            digits = "0" + digits
        if not mod97_ok(digits):
            continue
        before = text[max(0, m.start() - 60): m.start()]
        near_before = text[max(0, m.start() - 25): m.start()]
        around = text[max(0, m.start() - 120): m.end() + 120]
        labeled = be_prefix or bool(_LABEL_RE.search(before)) or bool(_FORM_BEFORE_RE.search(near_before))
        if short and not labeled:
            continue
        out.append({
            "digits": digits,
            "labeled": labeled,
            "be_prefix": be_prefix,
            "phone_ctx": bool(_PHONE_CTX_RE.search(near_before)) and not be_prefix,
            "credit_ctx": bool(_CREDIT_RE.search(around)),
            "snippet": " ".join(around.split())[:240],
        })
    return out


# --- text and names --------------------------------------------------------------
def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def norm_text(s: str) -> str:
    """Lower case, no accents, punctuation to spaces; padded so ' word ' marks a word."""
    s = strip_accents(s.lower())
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return f" {s.strip()} "


_LEGAL_FORMS = [
    "besloten vennootschap met beperkte aansprakelijkheid", "besloten vennootschap",
    "naamloze vennootschap", "commanditaire vennootschap", "cooperatieve vennootschap",
    "vereniging zonder winstoogmerk", "societe anonyme", "societe privee a responsabilite limitee",
    "societe a responsabilite limitee", "societe cooperative", "association sans but lucratif",
    "bvba", "sprl", "scrl", "cvba", "comm v", "commv", "comm va", "gcv", "vof", "snc", "scs",
    "bv", "nv", "sa", "srl", "cv", "sc", "vzw", "asbl", "ivzw", "aisbl", "esv", "ltd", "gmbh",
    "ebvba", "eenmanszaak",
]
_LEGAL_RE = re.compile(r" (?:" + "|".join(re.escape(f) for f in sorted(_LEGAL_FORMS, key=len, reverse=True)) + r") ")


def norm_name(name: str) -> str:
    """Company name without its legal form, normalised, no padding."""
    s = norm_text(name.replace(".", ""))  # 'B.V.B.A.' -> 'BVBA'
    prev = None
    while prev != s:
        prev = s
        s = _LEGAL_RE.sub(" ", s)
    return " ".join(s.split())


def name_variants(names: list[str]) -> list[str]:
    """Natural persons are 'Surname, First name' in the KBO, 'First name Surname' on sites."""
    out = list(names)
    for n in names:
        if n.count(",") == 1:
            last, first = (x.strip() for x in n.split(","))
            if last and first:
                out.append(f"{first} {last}")
    return out


# --- phones, e-mail, domains -----------------------------------------------------
def phone_key(s: str) -> str | None:
    """Phone number -> last 8 (landline) or 9 (mobile) digits, without country code."""
    d = re.sub(r"\D", "", s)
    if d.startswith("0032"):
        d = d[4:]
    elif d.startswith("32") and len(d) >= 10:
        d = d[2:]
    d = d.lstrip("0")
    if len(d) < 8 or len(d) > 9:
        return None
    return d


_PHONE_RE = re.compile(r"(?:\+32|0032|\b0)[\s./()\-]*\d(?:[\s./\-]*\d){7,8}\b")
_EMAIL_RE = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")


def find_phones(text: str) -> set[str]:
    return {k for k in (phone_key(m.group(0)) for m in _PHONE_RE.finditer(text)) if k}


def find_emails(text: str) -> set[str]:
    return {e.lower().strip(".") for e in _EMAIL_RE.findall(text)}


def registered_domain(host: str) -> str:
    host = host.lower().strip(".").split(":")[0]
    parts = host.split(".")
    if len(parts) >= 3 and ".".join(parts[-2:]) in {"ac.be", "co.uk", "com.au", "co.nl"}:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def web_to_domain(value: str) -> str | None:
    """A KBO WEB value ('http://www.x.be/nl') -> 'x.be'."""
    v = value.strip().strip("'\"").lower()
    v = re.sub(r"^[a-z]+://", "", v)
    v = re.sub(r"^www\d?\.", "", v)
    v = v.split("/")[0].split("?")[0].split(":")[0].strip(" .,;")
    return v if "." in v and " " not in v else None


def email_to_domain(value: str) -> str | None:
    v = value.strip().strip("'\"").lower()
    if "@" not in v:
        return None
    d = v.rsplit("@", 1)[1].strip(" .,;>")
    return d if "." in d and " " not in d else None
