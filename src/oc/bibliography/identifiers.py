"""One spelling for each identifier.

An identifier is recognised only where its form or address defines it. A title
that looks like a match, or a venue that looks refereed, is never evidence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlsplit

from oc.bibliography.reasons import BibliographyReason as R
from oc.core.errors import OcError

_DOI = re.compile(r"10\.\d{4,9}(?:\.\d+)*/\S+")
_ARXIV_NEW = r"\d{2}(?:0[1-9]|1[0-2])\.\d{4,5}"
_ARXIV_OLD = r"[a-z][a-z-]*(?:\.[A-Za-z]{2})?/\d{2}(?:0[1-9]|1[0-2])\d{3}"
_ARXIV = re.compile(rf"({_ARXIV_NEW}|{_ARXIV_OLD})(?:v([1-9]\d{{0,3}}))?", re.IGNORECASE)
_EPRINT = re.compile(r"((?:19|20)\d{2})/0*([1-9]\d{0,4})")
_ISBN = re.compile(r"(?:97[89])?\d{9}[\dXx]")
_STANDARD = re.compile(
    r"(?:(EIP|ERC|BIP|BCP|STD|W3C|IEEE|ISO|FIPS|NIST\s?SP|SP)[\s:-]*)"
    r"([0-9][0-9A-Za-z]*(?:[.-][0-9A-Za-z]+)*(?::\d{4})?)",
    re.IGNORECASE,
)
_RFC = re.compile(r"(?:rfc)[\s:-]*0*([1-9]\d{0,4})", re.IGNORECASE)

# Addresses that contain a DOI by the publisher's own scheme.
_DOI_HOSTS = {
    "doi.org", "dx.doi.org", "www.doi.org", "dl.acm.org", "link.springer.com",
    "epubs.siam.org", "pubsonline.informs.org", "www.journals.uchicago.edu",
    "journals.uchicago.edu", "onlinelibrary.wiley.com", "www.aeaweb.org",
    "www.tandfonline.com", "journals.sagepub.com", "royalsocietypublishing.org",
}  # fmt: skip
_TRACKING = re.compile(r"(?:utm_[a-z]+|fbclid|gclid)=[^&]*", re.IGNORECASE)
_UNRESERVED = re.compile(r"%([0-9A-Fa-f]{2})")

# The order in which identifiers name a version that has several.
SCHEMES = (
    "doi", "rfc", "arxiv", "eprint", "eip", "bip", "bcp", "std", "fips", "nist-sp", "w3c",
    "ieee", "iso", "isbn", "dblp", "openalex", "url",
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class Identifier:
    """`version` is set only when the identifier itself names one revision."""

    scheme: str
    value: str
    version: int | None = None

    def __str__(self) -> str:
        return f"{self.scheme}:{self.value}" + (f"v{self.version}" if self.version else "")

    @property
    def base(self) -> Identifier:
        """The same item, whichever revision."""
        return Identifier(self.scheme, self.value)

    @property
    def order(self) -> tuple[int, str, int]:
        return SCHEMES.index(self.scheme), self.value, self.version or 0


def _invalid(detail: str) -> OcError:
    return OcError(R.BIBLIOGRAPHY_IDENTIFIER_INVALID, detail)


def _trim(text: str) -> str:
    """Drop sentence punctuation, but keep a bracket that the identifier opened."""
    while text:
        last = text[-1]
        if last in ".,;:'\"" or any(
            last == close and text.count(close) > text.count(start)
            for start, close in ("()", "[]", "<>", "{}")
        ):
            text = text[:-1]
        else:
            break
    return text


def doi(text: str) -> Identifier:
    """DOIs compare without regard to case. RFC and arXiv DOIs name those series."""
    value = _trim(text.strip())
    if not _DOI.fullmatch(value) or not value.isprintable():
        raise _invalid("not a DOI")
    value = value.lower()
    if match := re.fullmatch(r"10\.17487/rfc0*([1-9]\d*)", value):
        return Identifier("rfc", match[1])
    if value.startswith("10.48550/arxiv."):
        return arxiv(value.removeprefix("10.48550/arxiv."))
    return Identifier("doi", value)


def arxiv(text: str) -> Identifier:
    match = _ARXIV.fullmatch(text.strip())
    if match is None:
        raise _invalid("not an arXiv identifier")
    value = match[1].lower()
    if "/" in value:  # math.GT/0309136 and math/0309136 are one paper
        archive, number = value.split("/")
        value = f"{archive.split('.')[0]}/{number}"
    elif (len(value) == 10) != (int(value[:4]) >= 1501):
        raise _invalid("an arXiv number has the wrong length for its month")
    return Identifier("arxiv", value, int(match[2]) if match[2] else None)


def isbn(text: str) -> Identifier:
    """Always the 13-digit form."""
    digits = re.sub(r"[\s-]", "", text).upper()
    if not _ISBN.fullmatch(digits):
        raise _invalid("not an ISBN")
    if len(digits) == 10:
        total = sum((10 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(digits))
        if total % 11:
            raise _invalid("an ISBN has a wrong check digit")
        body = "978" + digits[:9]
        check = -sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(body)) % 10
        return Identifier("isbn", body + str(check))
    if "X" in digits or sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(digits)) % 10:
        raise _invalid("an ISBN has a wrong check digit")
    return Identifier("isbn", digits)


def normal_url(text: str) -> str:
    """An address without the differences that never change what it names.

    The scheme, host case, default port, fragment and tracking parameters go.
    Path case, a final slash and other parameters can matter, so they stay.
    """
    try:
        parts = urlsplit(text.strip())
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        raise _invalid("not a web address") from None
    if parts.scheme not in ("http", "https") or not host or parts.username is not None:
        raise _invalid("not a public web address")
    if re.search(r"[\s\x00-\x1f\\]", text.strip()):
        raise _invalid("an address contains a space or control character")

    def unescape(match: re.Match[str]) -> str:
        char = chr(int(match[1], 16))
        return char if re.fullmatch(r"[A-Za-z0-9._~-]", char) else match[0].upper()

    path = _UNRESERVED.sub(unescape, quote(parts.path or "/", safe="/%:@!$&'()*+,;=~"))
    query = "&".join(p for p in parts.query.split("&") if p and not _TRACKING.fullmatch(p))
    where = host if port in (None, 80, 443) else f"{host}:{port}"
    return f"https://{where}{path}" + (f"?{query}" if query else "")


def from_url(text: str) -> Identifier:
    """The identifier an address contains by its owner's scheme, or the address itself."""
    address = normal_url(text)
    parts = urlsplit(address)
    host, path = parts.netloc, unquote(parts.path)
    if host in _DOI_HOSTS:
        if match := re.search(r"/(10\.\d{4,9}/.+)", path):
            return doi(re.sub(r"(?:\.pdf|/(?:full|abstract|pdf|epdf))$", "", match[1]))
        if match := re.search(r"(?:^|&)id=(10\.\d{4,9}/[^&]+)", unquote(parts.query)):
            return doi(match[1])
    if host in ("arxiv.org", "www.arxiv.org", "export.arxiv.org"):
        if match := re.fullmatch(r"/(?:abs|pdf|html)/(.+?)(?:\.pdf)?/?", path):
            return arxiv(match[1])
    if host in ("www.rfc-editor.org", "rfc-editor.org", "datatracker.ietf.org", "tools.ietf.org"):
        if match := re.search(r"/rfc0*([1-9]\d*)(?:\.(?:html|txt|pdf|xml|json))?/?$", path):
            return Identifier("rfc", match[1])
    if host == "eprint.iacr.org":
        if match := re.fullmatch(r"/(\d{4}/\d{1,5})(?:\.pdf)?/?", path):
            return parse(f"eprint:{match[1]}")
    if host == "eips.ethereum.org":
        if match := re.fullmatch(r"/EIPS/eip-(\d+)/?", path):
            return Identifier("eip", match[1])
    return Identifier("url", address)


def parse(text: str) -> Identifier:
    """Read one identifier written in any common way."""
    text = text.strip()
    if re.match(r"https?://", text, re.IGNORECASE):
        return from_url(text)
    label, _, rest = text.partition(":")
    match label.strip().lower():
        case "url":
            return Identifier("url", normal_url(rest))
        case "doi":
            return doi(unquote(rest) if "%" in rest else rest)
        case "arxiv":
            return arxiv(re.sub(r"\s*\[[\w.-]+\]$", "", rest))
        case "isbn":
            return isbn(rest)
        case "eprint":
            if found := _EPRINT.fullmatch(rest.strip()):
                return Identifier("eprint", f"{found[1]}/{found[2]}")
            raise _invalid("not an ePrint report number")
        case "openalex" | "dblp" as scheme if re.fullmatch(r"[\w./-]{1,200}", rest.strip()):
            return Identifier(scheme, rest.strip())
    if _DOI.fullmatch(text):
        return doi(text)
    if found := _RFC.fullmatch(text):
        return Identifier("rfc", found[1])
    if found := _STANDARD.fullmatch(text):
        body = re.sub(r"\s", "", found[1].lower())
        body = {"erc": "eip", "sp": "nist-sp", "nistsp": "nist-sp"}.get(body, body)
        return Identifier(body, found[2].lower())
    if _ARXIV.fullmatch(text):
        return arxiv(text)
    raise _invalid("no known identifier")
