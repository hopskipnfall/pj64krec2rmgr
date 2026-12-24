"""This machine's settings for pj64krec2rmgr, read from one optional INI file.

The file is the one named by the environment variable PJ64KREC2RMGR_CONFIG, else
pj64krec2rmgr.ini at the top of the repository (git-ignored). Copy
pj64krec2rmgr.example.ini to start one. Without a file everything has a default
that works on one machine. Standard library only.
"""
import configparser
import os

ENV = "PJ64KREC2RMGR_CONFIG"
REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
DEFAULT_PATH = os.path.join(REPO, "pj64krec2rmgr.ini")


def path():
    return os.environ.get(ENV) or DEFAULT_PATH


def describe():
    """The config file in use, or "none" with where one was looked for."""
    p = path()
    return p if os.path.exists(p) else "none (no %s; every setting has its default)" % p


def _load():
    cp = configparser.ConfigParser(interpolation=None)
    p = path()
    if os.path.exists(p):
        with open(p, encoding="utf-8-sig") as f:
            cp.read_file(f)
    elif os.environ.get(ENV):
        raise FileNotFoundError("%s names %s, which does not exist" % (ENV, p))
    return cp


_CONFIG = _load()


def get(section, key, default=""):
    """The stripped value, or default when the key is absent or empty."""
    return _CONFIG.get(section, key, fallback="").strip() or default


def get_path(section, key, default=""):
    v = get(section, key, default)
    return os.path.expanduser(v) if v else v


def get_list(section, key):
    """Comma-separated values as a tuple (empty when absent)."""
    return tuple(x.strip() for x in get(section, key).replace("\n", ",").split(",") if x.strip())


def get_bool(section, key, default):
    """yes/no, true/false, on/off, 1/0; default when the key is absent or empty."""
    v = get(section, key).lower()
    if not v:
        return default
    if v not in _CONFIG.BOOLEAN_STATES:
        raise ValueError("%s: [%s] %s must be yes or no, not %r" % (path(), section, key, v))
    return _CONFIG.BOOLEAN_STATES[v]
