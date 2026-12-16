"""Tests for FlashDash's sign-in gate and pasted-code guard rails."""
import ast
import builtins
import os
import sys
import types

import pytest

APP_DIR = os.path.join(os.path.dirname(__file__), "..", "app")
sys.path.insert(0, APP_DIR)

import access  # noqa: E402


def user(**kw):
    base = {"email": "cam@sunderstorm.com", "email_verified": True,
            "hd": "sunderstorm.com", "name": "Cam"}
    base.update(kw)
    return base


# ── who may sign in ────────────────────────────────────────────────────────

def test_company_workspace_account_allowed():
    assert access.is_allowed(user())


def test_email_case_and_string_verified_flag():
    assert access.is_allowed(user(email="Cam@Sunderstorm.com",
                                  email_verified="true"))


@pytest.mark.parametrize("info", [
    user(email="someone@gmail.com", hd=None),            # outside account
    user(email="someone@gmail.com", hd="sunderstorm.com"),
    user(hd=None),                                        # personal Google account using a company address
    user(hd="other.com"),
    user(email_verified=False),
    user(email_verified=None),
    user(email=""),
    user(email="not-an-email"),
    {},
])
def test_others_refused(info):
    assert not access.is_allowed(info)


def test_allow_list_limits_to_listed_people():
    listed = ["cam@sunderstorm.com", " Kevins@sunderstorm.com "]
    assert access.is_allowed(user(), allowed_emails=listed)
    assert access.is_allowed(user(email="kevins@sunderstorm.com"),
                             allowed_emails=listed)
    assert not access.is_allowed(user(email="other@sunderstorm.com"),
                                 allowed_emails=listed)


def test_allow_list_as_comma_string():
    assert access.is_allowed(user(), allowed_emails="a@sunderstorm.com, cam@sunderstorm.com")
    assert not access.is_allowed(user(), allowed_emails="a@sunderstorm.com")


def test_allow_list_never_admits_outside_domain():
    assert not access.is_allowed(user(email="x@gmail.com", hd=None),
                                 allowed_emails=["x@gmail.com"])


# ── pasted-code guard rails ────────────────────────────────────────────────

def run(code, extra=None):
    env = {"__builtins__": access.safe_builtins(builtins),
           "st": access.SnippetStreamlit(fake_st()), "pd": None}
    env.update(extra or {})
    access.check_snippet(code)
    exec(code, env)
    return env


def fake_st():
    st = types.SimpleNamespace()
    st.secrets = {"auth": {"client_secret": "x"}}
    st.user = {"email": "cam@sunderstorm.com"}
    st.login = st.logout = lambda: None
    st.plotly_chart = lambda *a, **k: "chart"
    st.write = lambda *a, **k: "written"
    return st


def test_normal_chart_snippet_runs():
    env = run("import math\nfig = 'f'\nout = st.plotly_chart(fig, use_container_width=True)\n"
              "n = len([1, 2, 3]) + math.floor(1.5)")
    assert env["out"] == "chart" and env["n"] == 4


@pytest.mark.parametrize("code", [
    "x = st.secrets",
    "x = getattr(st, 'secrets')",
    "x = getattr(getattr(st, '__class__'), '__getattr__')",
    "x = st.user",
    "st.login()",
    "x = st._st",
    "x = st._StreamlitView__x",
])
def test_streamlit_secrets_and_sign_in_hidden(code):
    with pytest.raises((AttributeError, NameError, access.SnippetRejected)):
        run(code)


@pytest.mark.parametrize("mod", ["os", "sys", "subprocess", "streamlit",
                                 "boto3", "ctypes", "io", "urllib", "socket",
                                 "importlib", "pickle"])
def test_risky_imports_blocked(mod):
    with pytest.raises(ImportError):
        run(f"import {mod}")
    with pytest.raises(ImportError):
        run(f"from {mod.split('.')[0]} import *")


@pytest.mark.parametrize("code", [
    "x = ().__class__.__bases__[0].__subclasses__()",
    "x = __builtins__",
    "x = __import__('os')",
    "def __init__(self): pass",
    "x = (lambda: 0).__globals__",
])
def test_dunder_escapes_rejected(code):
    with pytest.raises(access.SnippetRejected):
        access.check_snippet(code)


@pytest.mark.parametrize("name", ["open", "eval", "exec", "compile",
                                  "globals", "vars", "getattr", "setattr"])
def test_risky_builtins_removed(name):
    with pytest.raises(NameError):
        run(f"x = {name}")


def test_view_has_no_attribute_leading_to_real_module():
    view = access.SnippetStreamlit(fake_st())
    real_attrs = [n for n in dir(type(view)) if not n.startswith("__")]
    assert real_attrs == []
    assert not hasattr(view, "_st")


def test_snippet_cannot_replace_st_attributes():
    with pytest.raises(AttributeError):
        run("st.write = None")


# ── wiring in the app file ─────────────────────────────────────────────────

def _app_source():
    with open(os.path.join(APP_DIR, "shipped_engine_v1.py"), encoding="utf-8") as fh:
        return fh.read()


def test_app_compiles():
    compile(_app_source(), "shipped_engine_v1.py", "exec")


def test_gate_runs_before_anything_after_login():
    src = _app_source()
    gate = src.index("if not is_allowed(st.user")
    assert src.index("st.user.is_logged_in") < gate
    assert gate < src.index('with st.expander("🤓 How to use this tool"')
    assert gate < src.index("exec(code_to_run, sandbox)")
    # the refused branch stops the script
    refused = src[gate:src.index("else:", gate)]
    assert "st.stop()" in refused


def test_exec_is_checked_and_uses_restricted_st():
    src = _app_source()
    exec_at = src.index("exec(code_to_run, sandbox)")
    assert src.rindex("check_snippet(code_to_run)", 0, exec_at) < exec_at
    assert '"st": SnippetStreamlit(st)' in src
    tree = ast.parse(src)
    raw_st = [n for n in ast.walk(tree) if isinstance(n, ast.Dict)
              and any(isinstance(k, ast.Constant) and k.value == "st" for k in n.keys)
              and any(isinstance(v, ast.Name) and v.id == "st" for v in n.values)]
    assert not raw_st, "snippet globals must not receive the real st module"


def test_xsrf_protection_on():
    cfg = open(os.path.join(APP_DIR, "..", ".streamlit", "config.toml"), encoding="utf-8").read()
    assert "enableXsrfProtection = true" in cfg
    assert "enableXsrfProtection = false" not in cfg
