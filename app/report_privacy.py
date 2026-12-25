"""Keep exception reports useful without writing credentials or machine paths."""
import re
import traceback

# Mask whole header values, including quoted JSON fields and embedded spaces.
_HEADER=re.compile(r"""(?im)\b(authorization|proxy-authorization|cookie|set-cookie|api[-_]?key|access[-_]?token|refresh[-_]?token|password|client[-_]?secret)["']?[ \t]*[:=][ \t]*[^\r\n]+""")
_TOKEN=re.compile(r"""(?i)(?<![a-z0-9])(?:bearer\s+[^\s"',]+|(?:sk-|gh[pousr]_|github_pat_|hf_|xox[baprs]-)[a-z0-9_-]{8,})""")
_URL=re.compile(r"""(?i)\b(?:https?|file)://[^\s"'<>]+""")
_EMAIL=re.compile(r"""(?i)\b[\w.+-]{1,96}@[\w.-]{1,128}\.[a-z]{2,16}\b""")
_LOCATION=re.compile(r"""(?i)(?<![\w])(?:[a-z]:[\\/]|\\\\[^\\/\r\n]+[\\/]|/(?:users|home)/)[^\r\n"']*""")
_IDENTIFIER=re.compile(r"""(?i)(?<![a-z0-9])(?:BV[a-z0-9]{10}|av[0-9]{5,})(?![a-z0-9])""")


def redacted(detail):
    detail=_HEADER.sub(r'\1=<private>',str(detail))
    detail=_TOKEN.sub('<key>',detail)
    detail=_URL.sub('<url>',detail)
    detail=_LOCATION.sub('<local>',detail)
    detail=_EMAIL.sub('<email>',detail)
    return _IDENTIFIER.sub('<media>',detail)


def error_report(*exception):
    text=''.join(traceback.format_exception(*exception)) if exception else traceback.format_exc()
    return redacted(text)
