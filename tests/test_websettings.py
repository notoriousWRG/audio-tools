"""The web page's own settings (#126): theme choice persists, unknown themes are refused, themes come from themes/."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rune-sync"))
import websettings  # noqa: E402


def themes(tmp_path, *names):
    for n in names:
        (tmp_path / "themes" / n).mkdir(parents=True)
        (tmp_path / "themes" / n / "theme.json").write_text("{}")
    (tmp_path / "themes" / "junk").mkdir(parents=True, exist_ok=True)       # no theme.json: not a theme
    return tmp_path / "themes"


def test_real_themes_listed():
    assert {"default", "aurora"} <= set(websettings.themes())


def test_default_is_aurora_when_nothing_saved(tmp_path):
    root = themes(tmp_path, "default", "aurora")
    s = websettings.load(tmp_path / "s.json", root)
    assert s == {"theme": "aurora", "themes": ["aurora", "default"], "checks_run": None}


def test_choice_persists_and_reloads(tmp_path):
    root, f = themes(tmp_path, "default", "aurora"), tmp_path / "s.json"
    cur, err = websettings.save({"theme": "default"}, f, root)
    assert err is None and cur["theme"] == "default"
    assert websettings.load(f, root)["theme"] == "default"


def test_unknown_theme_refused_and_not_saved(tmp_path):
    root, f = themes(tmp_path, "default", "aurora"), tmp_path / "s.json"
    cur, err = websettings.save({"theme": "../../etc"}, f, root)
    assert err and cur["theme"] == "aurora" and not f.exists()


def test_saved_theme_that_was_removed_falls_back(tmp_path):
    root, f = themes(tmp_path, "default", "aurora"), tmp_path / "s.json"
    f.write_text('{"theme": "gone"}')
    assert websettings.load(f, root)["theme"] == "aurora"


def test_garbage_file_falls_back(tmp_path):
    root, f = themes(tmp_path, "aurora"), tmp_path / "s.json"
    f.write_text("[1, 2")
    assert websettings.load(f, root)["theme"] == "aurora"
    f.write_text("[1]")
    assert websettings.load(f, root)["theme"] == "aurora"


def test_checks_run_time_kept_with_the_theme(tmp_path):
    root, f = themes(tmp_path, "default", "aurora"), tmp_path / "s.json"
    websettings.save({"theme": "default"}, f, root)
    cur, err = websettings.save({"checks_run": 1700000000}, f, root)
    assert err is None and cur["checks_run"] == 1700000000 and cur["theme"] == "default"
    assert websettings.save({"checks_run": "yesterday"}, f, root)[1]
    assert websettings.save({"checks_run": True}, f, root)[1]
