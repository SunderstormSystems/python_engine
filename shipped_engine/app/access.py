"""Access and snippet safety helpers for FlashDash.

Kept free of Streamlit imports so they can be unit-tested on their own.

* ``is_allowed`` decides who may use the app after Google sign-in: a verified
  Google Workspace account on the company domain, or, when an explicit
  allow-list is configured, only the listed addresses.
* ``check_snippet`` and ``SnippetStreamlit`` make pasted code harder to abuse.
  They are NOT a security boundary: pasted code still runs inside the app
  process. The sign-in gate is what keeps outsiders out.
"""
from __future__ import annotations

import ast
from typing import Any, Iterable, Mapping, Optional

DEFAULT_ALLOWED_DOMAIN = "sunderstorm.com"


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() == "true"


def normalise_emails(values: Optional[Iterable[Any]]) -> set[str]:
    if not values:
        return set()
    if isinstance(values, str):
        values = values.replace(";", ",").split(",")
    return {str(v).strip().lower() for v in values if str(v).strip()}


def is_allowed(
    user_info: Mapping[str, Any],
    allowed_domain: str = DEFAULT_ALLOWED_DOMAIN,
    allowed_emails: Optional[Iterable[Any]] = None,
) -> bool:
    """True only for a verified company Google account (and, when an
    allow-list is set, only for an address on it)."""
    email = str(user_info.get("email") or "").strip().lower()
    if not email or "@" not in email:
        return False
    if not _truthy(user_info.get("email_verified")):
        return False
    domain = (allowed_domain or DEFAULT_ALLOWED_DOMAIN).strip().lower()
    # Both the address and Google's hosted-domain claim must be the company
    # domain; "hd" is only present for Google Workspace accounts, so a
    # personal Google account using a company address is refused.
    if email.rsplit("@", 1)[1] != domain:
        return False
    if str(user_info.get("hd") or "").strip().lower() != domain:
        return False
    listed = normalise_emails(allowed_emails)
    if listed and email not in listed:
        return False
    return True


# ── Pasted-code guard rails (defence in depth, not a sandbox) ──────────────

BLOCKED_MODULES = frozenset({
    "os", "sys", "subprocess", "socket", "shutil", "pathlib", "importlib",
    "inspect", "builtins", "pkg_resources",
    # added: credentials, process, network, file and introspection escapes
    "streamlit", "boto3", "botocore", "s3transfer", "ctypes", "cffi",
    "multiprocessing", "threading", "concurrent", "asyncio", "signal",
    "pty", "fcntl", "posix", "nt", "resource", "gc", "code", "codeop",
    "pickle", "marshal", "shelve", "dill", "tempfile", "glob", "io",
    "urllib", "urllib3", "requests", "http", "httpx", "ftplib", "smtplib",
    "telnetlib", "ssl", "webbrowser", "runpy", "zipimport", "site",
    "sqlite3", "dbm", "mmap", "secrets", "authlib", "tornado",
})

BLOCKED_BUILTINS = frozenset({
    "open", "compile", "eval", "exec", "input", "exit", "quit", "help",
    "breakpoint", "importlib", "globals", "locals", "vars", "memoryview",
    "getattr", "setattr", "delattr",
})

# Streamlit features a snippet never needs: secrets, sign-in state and
# outbound connections.
BLOCKED_ST_ATTRS = frozenset({
    "secrets", "user", "experimental_user", "login", "logout", "connection",
    "experimental_connection", "context", "query_params",
    "experimental_get_query_params", "experimental_set_query_params",
    "session_state", "runtime", "web", "config", "components",
})


class SnippetRejected(ValueError):
    """Raised when pasted code uses something FlashDash does not allow."""


def safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    """__import__ replacement for pasted code."""
    if level:
        raise ImportError("Relative imports are blocked in FlashDash snippets.")
    base = name.split(".")[0]
    if base in BLOCKED_MODULES:
        raise ImportError(f"Import of '{base}' is blocked in FlashDash snippets.")
    return __import__(name, globals, locals, fromlist, level)


def check_snippet(code: str) -> None:
    """Reject pasted code that reaches for double-underscore names or
    attributes (the usual way out of a restricted exec)."""
    try:
        tree = ast.parse(code or "", mode="exec")
    except SyntaxError:
        return  # let exec report the syntax error normally
    for node in ast.walk(tree):
        name = None
        if isinstance(node, ast.Attribute):
            name = node.attr
        elif isinstance(node, ast.Name):
            name = node.id
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                               ast.ClassDef)):
            name = node.name
        elif isinstance(node, ast.alias):
            name = node.name.split(".")[0]
        if name and name.startswith("__") and name != "__hint__":
            raise SnippetRejected(
                f"'{name}' is not allowed in FlashDash snippets.")
        if isinstance(node, ast.Attribute) and node.attr in {"secrets"}:
            raise SnippetRejected("Reading app secrets is not allowed.")


def safe_builtins(builtins_module) -> dict:
    allowed = {
        name: getattr(builtins_module, name)
        for name in dir(builtins_module)
        if name not in BLOCKED_BUILTINS and not name.startswith("_")
    }
    allowed["__import__"] = safe_import
    return allowed


def SnippetStreamlit(st_module):
    """Read-only view of the streamlit module for pasted code: charts, tables
    and text work; secrets, sign-in state and connections do not.

    The real module is held in a closure (not an attribute), so the view
    exposes no attribute that leads back to it.
    """

    class StreamlitView:
        __slots__ = ()

        def __getattr__(self, name: str):
            if name.startswith("_") or name in BLOCKED_ST_ATTRS:
                raise AttributeError(
                    f"st.{name} is not available in FlashDash snippets.")
            return getattr(st_module, name)

        def __setattr__(self, name, value):
            raise AttributeError("FlashDash snippets cannot change st.")

        def __dir__(self):
            return [n for n in dir(st_module)
                    if not n.startswith("_") and n not in BLOCKED_ST_ATTRS]

    return StreamlitView()
