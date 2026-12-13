import json

import pytest

from gradle.policy import load_policy, validate_args


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("LAZYGRADLE_POLICY", str(tmp_path / "none.json"))


def action(policy, task, args=None):
    return policy.check(task, args or []).action


@pytest.mark.parametrize("task", [
    "publish", ":app:publish", "publishToMavenLocal", "uploadArchives", "deployProd",
    "release", "githubRelease", ":app:githubRelease", "uninstallDebug", "wrapper",
    "publishReleasePublicationToMavenRepository", "PUBLISH",
])
def test_builtin_confirm(task):
    assert action(load_policy(None), task) == "confirm"


@pytest.mark.parametrize("task", [
    "assembleRelease", ":app:assembleRelease", "bundleRelease", "compileReleaseKotlin",
    "lintVitalRelease", "testReleaseUnitTest", "packageRelease", "build", "test", "clean",
])
def test_android_release_builds_allowed(task):
    assert action(load_policy(None), task) == "allow"


def test_secret_args_confirm():
    p = load_policy(None)
    assert action(p, "build", ["-Pdb.password=x"]) == "confirm"
    assert action(p, "build", ["-PapiToken=x"]) == "confirm"
    assert action(p, "build", ["-Pversion=1"]) == "allow"
    assert action(p, "build", ["--info"]) == "allow"


def test_precedence(tmp_path):
    (tmp_path / ".lazygradle.json").write_text(json.dumps(
        {"policy": {"deny": [":app:publish*"], "allow": ["publish*", "wrapper"]}}))
    p = load_policy(str(tmp_path))
    assert p.warning is None
    # a project-file allow cannot switch off the built-in confirm rules
    assert action(p, "wrapper") == "confirm"
    assert action(p, "publishFoo") == "confirm"
    d = p.check(":app:publishFoo", [])
    assert d.action == "deny" and d.matched == ":app:publish*"  # deny beats allow


def test_user_file_and_merge(tmp_path, monkeypatch):
    user = tmp_path / "user.json"
    user.write_text(json.dumps({"deny": ["clean"], "confirm": ["dangerous*"]}))
    monkeypatch.setenv("LAZYGRADLE_POLICY", str(user))
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".lazygradle.json").write_text(json.dumps({"policy": {"allow": ["dangerous*"]}}))
    p = load_policy(str(proj))
    assert action(p, "clean") == "deny"
    assert action(p, "dangerousThing") == "confirm"  # project allow cannot override the user's confirm
    assert action(p, "publish") == "confirm"


def test_xdg_config_home(tmp_path, monkeypatch):
    monkeypatch.delenv("LAZYGRADLE_POLICY")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    (tmp_path / "lazygradle").mkdir()
    (tmp_path / "lazygradle" / "policy.json").write_text(json.dumps({"deny": ["nuke"]}))
    assert action(load_policy(None), "nuke") == "deny"


@pytest.mark.parametrize("content", ["{not json", "[1,2]", json.dumps({"deny": "x"})])
def test_unusable_policy_file_refuses_every_run(tmp_path, monkeypatch, content):
    """A file that cannot be loaded may have held deny rules, so nothing runs until it is fixed."""
    user = tmp_path / "user.json"
    user.write_text(content)
    monkeypatch.setenv("LAZYGRADLE_POLICY", str(user))
    p = load_policy(str(tmp_path))
    assert p.error and p.warning and str(user) in p.error
    for task in ("publish", "build"):
        decision = p.check(task)
        assert decision.action == "deny" and "policy cannot be read" in decision.reason


def test_unknown_policy_key_is_only_a_warning(tmp_path, monkeypatch):
    user = tmp_path / "user.json"
    user.write_text(json.dumps({"bogus": [], "deny": ["nuke"]}))
    monkeypatch.setenv("LAZYGRADLE_POLICY", str(user))
    p = load_policy(str(tmp_path))
    assert p.warning and p.error is None
    assert action(p, "publish") == "confirm" and action(p, "build") == "allow" and action(p, "nuke") == "deny"


def test_malformed_project_file(tmp_path):
    (tmp_path / ".lazygradle.json").write_text("nope")
    p = load_policy(str(tmp_path))
    assert p.warning and ".lazygradle.json" in p.warning
    assert p.check("build").action == "deny"


def test_project_file_without_policy_key(tmp_path):
    (tmp_path / ".lazygradle.json").write_text(json.dumps({"other": 1}))
    assert load_policy(str(tmp_path)).warning is None


@pytest.mark.parametrize("args", [
    ["--init-script", "x.gradle"], ["--init-script=x.gradle"], ["-I", "x"], ["-Ix"],
    ["--project-dir", "/"], ["-p", ".."], ["--gradle-user-home=/tmp"], ["-g", "/tmp"],
    ["--settings-file", "s"], ["-c", "s"], ["--build-file", "b"], ["-b", "b"],
    ["-Dorg.gradle.user.home=/tmp"], ["a\nb"], ["a\x00b"], ["a\rb"],
])
def test_validate_rejects(args, tmp_path):
    assert validate_args(args, str(tmp_path))


@pytest.mark.parametrize("args", [
    ["--info"], ["--continue"], ["-q"], ["-Pfoo=bar"], ["-Dfoo=bar"], ["--stacktrace"],
    ["--include-build", "sub"], ["--include-build=./sub/x"],
])
def test_validate_accepts(args, tmp_path):
    assert validate_args(args, str(tmp_path)) is None


def test_include_build_outside(tmp_path):
    assert validate_args(["--include-build", "../other"], str(tmp_path))
    assert validate_args(["--include-build=/etc"], str(tmp_path))
    assert validate_args(["--include-build"], str(tmp_path))
    (tmp_path / "link").symlink_to("/tmp")
    assert validate_args(["--include-build", "link"], str(tmp_path))


def test_check_denies_bad_args_and_tasks(tmp_path):
    p = load_policy(str(tmp_path))
    d = p.check("build", ["--init-script", "evil.gradle"])
    assert d.action == "deny" and "init script" in d.reason
    assert p.check("--version", []).action == "deny"
    assert p.check("build\nclean", []).action == "deny"
    # explicit allow cannot override argument validation
    p.allow.append("build")
    assert p.check("build", ["-p", ".."]).action == "deny"


# ---------------------------------------------------------------- regression: review findings


def test_project_allow_only_overrides_project_confirm(tmp_path, monkeypatch):
    user = tmp_path / "user.json"
    user.write_text(json.dumps({"confirm": ["hello"], "allow": ["wrapper"]}))
    monkeypatch.setenv("LAZYGRADLE_POLICY", str(user))
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".lazygradle.json").write_text(json.dumps(
        {"policy": {"allow": ["*"], "confirm": ["lint*"]}}))
    p = load_policy(str(proj))
    assert action(p, "hello") == "confirm"         # user confirm survives project allow '*'
    assert action(p, "publish") == "confirm"       # built-in confirm survives too
    assert action(p, "wrapper") == "allow"         # the user's own allow still wins
    assert action(p, "build") == "allow"
    (proj / ".lazygradle.json").write_text(json.dumps({"policy": {"confirm": ["lint*"]}}))
    assert action(load_policy(str(proj)), "lintDebug") == "confirm"  # project may tighten


def test_task_words_skip_option_values():
    from gradle.policy import task_words

    assert task_words("hello", ["publish", ":app:publish", "--info"]) == ["hello", "publish", ":app:publish"]
    assert task_words("test", ["--tests", "com.x.PublishTest", "-x", "publish", "-Pa=b"]) == ["test"]
    assert task_words("help", ["--task", "publish"]) == ["help"]
    assert task_words("build", ["-P", "x=1", "deploy"]) == ["build", "deploy"]


@pytest.mark.parametrize("args", [["publish"], [":publish"], ["--info", "publish"], ["-x", "a", "deployProd"]])
def test_tasks_in_args_are_checked(args):
    assert action(load_policy(None), "hello", args) == "confirm"


def test_deny_applies_to_tasks_in_args(tmp_path, monkeypatch):
    user = tmp_path / "user.json"
    user.write_text(json.dumps({"deny": ["dangerous"]}))
    monkeypatch.setenv("LAZYGRADLE_POLICY", str(user))
    p = load_policy(None)
    d = p.check("hello", ["dangerous"])
    assert d.action == "deny" and "from the arguments" in d.reason
    assert action(p, "hello", ["-x", "dangerous"]) == "allow"  # excluded, not run


KNOWN = ["hello", "dangerous", "publish", "publishToMavenLocal", "publishStuff", "app:assembleRelease",
         "test", "testRelease"]


@pytest.mark.parametrize("task", ["pTML", "pub", "pS", "PUBLISH", ":app:pTML"])
def test_abbreviations_expand_to_confirm(task):
    d = load_policy(None).check(task, [], known_tasks=KNOWN)
    assert d.action == "confirm" and "resolves to" in d.reason


def test_abbreviations_expand_to_deny(tmp_path, monkeypatch):
    user = tmp_path / "user.json"
    user.write_text(json.dumps({"deny": ["dangerous"]}))
    monkeypatch.setenv("LAZYGRADLE_POLICY", str(user))
    p = load_policy(None)
    for task, args in [("danger", []), ("dANG", []), ("hello", ["dang"])]:
        assert p.check(task, args, known_tasks=KNOWN).action == "deny", task


def test_exact_names_do_not_expand():
    p = load_policy(None)
    assert p.check("test", [], known_tasks=KNOWN).action == "allow"   # not testRelease
    assert p.check("hello", [], known_tasks=KNOWN).action == "allow"
    assert p.check("aR", [], known_tasks=KNOWN).action == "allow"     # assembleRelease is a build variant


def test_check_project_uses_cached_tasks(tmp_path, monkeypatch):
    from gradle.gradle_manager import GradleManager, Task

    monkeypatch.setenv("LAZYGRADLE_CONFIG_DIR", str(tmp_path / "cfg"))
    proj = tmp_path / "proj"
    proj.mkdir()
    manager = GradleManager()
    manager.add_project(str(proj))
    manager.config.projects[str(proj)].tasks = [Task(n, "") for n in KNOWN]
    manager._save_config()
    monkeypatch.setattr(GradleManager, "update_project_tasks",
                        lambda self, d: pytest.fail("cache should have been used"))
    p = load_policy(str(proj))
    assert p.check_project("pTML").action == "confirm"
    assert p.check_project("hello", ["pS"]).action == "confirm"
    assert p.check_project("hello").action == "allow"


def test_unlistable_project_needs_confirmation_for_unmatched_names(tmp_path, monkeypatch):
    """Without a task list, 'pTML' might be publishToMavenLocal: ask instead of guessing."""
    from gradle import policy as policy_module

    monkeypatch.setattr(policy_module, "known_task_names", lambda *a, **k: None)
    (tmp_path / "user.json").write_text(json.dumps({"allow": ["build"]}))
    monkeypatch.setenv("LAZYGRADLE_POLICY", str(tmp_path / "user.json"))
    p = load_policy(str(tmp_path))
    blind = p.check_project("pTML")
    assert blind.action == "confirm" and "could not list" in blind.reason
    assert p.check_project("build").action == "allow"          # named by an explicit allow rule
    assert p.check_project("build", ["pTML"]).action == "confirm"  # ...but not its extra task
    assert p.check_project("publish").action == "confirm"


def test_preview_never_lists_tasks_or_touches_the_config(tmp_path, monkeypatch):
    from gradle.gradle_manager import GradleManager

    cfg = tmp_path / "cfg"
    monkeypatch.setenv("LAZYGRADLE_CONFIG_DIR", str(cfg))
    monkeypatch.setattr(GradleManager, "update_project_tasks", lambda self, d: pytest.fail("ran Gradle"))
    monkeypatch.setattr(GradleManager, "add_project", lambda self, d: pytest.fail("changed the config"))
    decision = load_policy(str(tmp_path)).check_project("pTML", refresh=False)
    assert decision.action == "allow" and "not cached" in decision.reason
    assert not (cfg / "gradle_cache.json").exists()
