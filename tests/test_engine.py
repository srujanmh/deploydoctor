import pytest

from app.engine import diagnose_rules
from app.redact import redact
from app.samples import SAMPLES
from app.signatures import SIGNATURES, npm_package_for, pip_package_for

EXPECTED_ROOT = {
    "render-opencv": "opencv_libgl",
    "vercel-module-case": "node_module_missing",
    "render-env": "missing_env_var",
    "docker-crlf": "crlf_line_endings",
    "vercel-size": "vercel_function_too_large",
    "node-postgres": "db_localhost",
}


@pytest.mark.parametrize("sample", SAMPLES, ids=lambda s: s["id"])
def test_samples_find_expected_root_cause(sample):
    r = diagnose_rules(sample["log"])
    assert r["findings"], "no finding"
    assert r["findings"][0]["id"] == EXPECTED_ROOT[sample["id"]]
    assert r["findings"][0]["is_root_cause"]
    assert 0.5 < r["confidence"] <= 0.97


def test_symptom_ranked_below_real_cause():
    r = diagnose_rules(next(s for s in SAMPLES if s["id"] == "render-env")["log"])
    ids = [f["id"] for f in r["findings"]]
    assert ids.index("missing_env_var") < ids.index("port_not_bound")
    assert r["findings"][0]["values"]["var"] == "GROQ_API_KEY"
    assert r["findings"][0]["patches"][0]["content"] == "GROQ_API_KEY=\n"


def test_relative_import_is_refined():
    r = diagnose_rules("Module not found: Error: Can't resolve './components/Navbar' in '/vercel/path0/src'")
    f = r["findings"][0]
    assert "case" in f["title"].lower()
    assert "Navbar" in f["cause"]


def test_package_import_gets_npm_install_patch():
    r = diagnose_rules("Error: Cannot find module 'axios/lib/core'")
    assert r["findings"][0]["patches"][0]["content"] == "npm install axios --save\n"


def test_python_import_maps_to_pip_package():
    r = diagnose_rules("ModuleNotFoundError: No module named 'sklearn'")
    assert r["findings"][0]["patches"][0]["content"] == "scikit-learn\n"
    assert pip_package_for("cv2") == "opencv-python-headless"
    assert pip_package_for("google.generativeai") == "google-generativeai"
    assert npm_package_for("@tanstack/react-query/devtools") == "@tanstack/react-query"
    assert npm_package_for("./local") == ""


def test_env_var_capture_is_case_sensitive():
    r = diagnose_rules("TypeError: process is undefined\n")
    assert not any(f["id"] == "missing_env_var" for f in r["findings"])


def test_unknown_log_has_no_findings_but_excerpt():
    r = diagnose_rules("step 1 ok\nsomething weird happened: error 0xDEAD\ndone")
    assert r["findings"] == []
    assert r["error_excerpt"] and r["error_excerpt"][0]["line"] == 2


def test_postgres_scheme_and_oom():
    assert diagnose_rules("sqlalchemy.exc.NoSuchModuleError: Can't load plugin: sqlalchemy.dialects:postgres")[
        "findings"][0]["id"] == "sqlalchemy_postgres_scheme"
    assert diagnose_rules("==> Out of memory (used over 512Mi)\n==> exited with status 137")[
        "findings"][0]["id"] == "oom_killed"


def test_command_not_found_needs_shell_context():
    assert any(f["id"] == "command_not_found" for f in diagnose_rules("sh: 1: gunicorn: not found")["findings"])
    assert not any(f["id"] == "command_not_found" for f in diagnose_rules("Error: not found")["findings"])


def test_secrets_are_redacted_before_analysis():
    log = ("DATABASE_URL=postgres://admin:s3cr3tpass@db.example.com:5432/app\n"
           "OPENAI_API_KEY=sk-proj-abcdefghijklmnopqrstuvwxyz0123\n"
           "client = Groq(api_key=os.environ['GROQ_API_KEY'])\n")
    r = diagnose_rules(log)
    assert "s3cr3tpass" not in r["redacted_log"]
    assert "abcdefghijklmnop" not in r["redacted_log"]
    assert "os.environ['GROQ_API_KEY']" in r["redacted_log"]  # code that reads a key is not a secret
    assert r["stats"]["redactions"]


def test_redact_known_formats():
    text, fired = redact("ghp_" + "a" * 36 + " AKIAABCDEFGHIJKLMNOP AIza" + "b" * 35)
    assert "ghp_" not in text and "AKIA" not in text and "AIza" not in text
    assert {"github_token", "aws_access_key", "google_api_key"} <= set(fired)


def test_every_signature_is_well_formed():
    ids = [s.id for s in SIGNATURES]
    assert len(ids) == len(set(ids))
    for s in SIGNATURES:
        assert s.compiled and s.fixes and s.cause
        assert s.severity in {"critical", "high", "medium", "low"}
        if s.patch:
            assert isinstance(s.patch({}), list)  # patch makers must not crash without captures
