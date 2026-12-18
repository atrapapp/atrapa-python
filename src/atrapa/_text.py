"""Text helpers shared with the JS SDK's exact behaviour."""

import re

_SURROGATE = re.compile(r"[\ud800-\udfff]")

# The characters JavaScript's String.prototype.trim removes (WhiteSpace + LineTerminator). Python's
# str.strip() removes a different set (e.g. U+001C..U+001F, U+0085, but not U+FEFF), so header parsing
# uses this set to match the Atrapa API and the JS SDK exactly.
JS_WHITESPACE = (
    "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000\ufeff"
)


def js_trim(value: str) -> str:
    """``value.trim()`` as in JavaScript."""
    return value.strip(JS_WHITESPACE)


def js_utf8(value: str) -> bytes:
    """The UTF-8 bytes Node.js (``Buffer.from``, ``crypto``) and the Atrapa API produce for the same string.

    A Python str may hold surrogate code points, which ``str.encode("utf-8")`` refuses (UnicodeEncodeError). Read as
    UTF-16 like a JS string: a high surrogate followed by a low one is that pair's character, and every other
    surrogate becomes U+FFFD (what JS's ``toWellFormed()`` and its UTF-8 encoder do).
    """
    if not _SURROGATE.search(value):
        return value.encode("utf-8")
    joined = value.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass")
    return _SURROGATE.sub("\ufffd", joined).encode("utf-8")
