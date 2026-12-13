import os
from pathlib import Path

from gradle.introspect import describe_project, detect_plugins, parse_settings

FIXTURE = Path(__file__).parent / "fixtures" / "sample-project"


def write(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def mods(info: dict) -> dict:
    return {m["path"]: m for m in info["modules"]}


def test_fixture_project():
    info = describe_project(str(FIXTURE))
    assert info["root_project"] == "lazygradle-fixture"
    assert info["wrapper"]["version"] == "8.10"
    assert info["gradlew"]["exists"] is True
    assert info["build_dsl"] == "groovy"
    assert list(mods(info)) == [":"]
    assert info["cached_tasks"] is None


def test_groovy_settings(tmp_path):
    write(tmp_path / "settings.gradle", """
rootProject.name = 'demo'
// include 'commented'
include ':app', 'lib:core'
include(":svc")
include 'multi',
        'line'
project(':svc').projectDir = new File(settingsDir, 'services/svc')
""")
    name, modules, _, warnings = parse_settings(str(tmp_path))
    assert name == "demo"
    assert set(modules) == {":", ":app", ":lib", ":lib:core", ":svc", ":multi", ":line"}
    assert modules[":lib:core"] == tmp_path / "lib" / "core"
    assert modules[":svc"] == tmp_path / "services" / "svc"
    assert warnings == []


def test_kotlin_settings_and_nontrivial_override(tmp_path):
    write(tmp_path / "settings.gradle.kts", """
rootProject.name = "kdemo"
include(":a", ":a:b")
project(":a").projectDir = file(computeDir())
""")
    name, modules, _, warnings = parse_settings(str(tmp_path))
    assert name == "kdemo"
    assert modules[":a:b"] == tmp_path / "a" / "b"
    assert modules[":a"] == tmp_path / "a"
    assert any("Non-trivial" in w for w in warnings)


def test_plugins_and_java():
    text = """
plugins {
    id("org.jetbrains.kotlin.jvm") version "1.9.0"
    id 'com.android.library'
    kotlin("kapt")
    `java-library`
    application
    alias(libs.plugins.foo)
    // id("ignored")
}
apply plugin: 'maven-publish'
"""
    assert detect_plugins(text) == [
        "org.jetbrains.kotlin.jvm", "com.android.library", "org.jetbrains.kotlin.kapt",
        "java-library", "application", "alias:libs.plugins.foo", "maven-publish"]


def test_module_details(tmp_path):
    write(tmp_path / "settings.gradle.kts", 'include(":app")')
    write(tmp_path / "build.gradle.kts", "plugins { java }")
    write(tmp_path / "app/build.gradle.kts", """
plugins { id("application") }
java { toolchain { languageVersion.set(JavaLanguageVersion.of(21)) } }
sourceCompatibility = JavaVersion.VERSION_17
""")
    (tmp_path / "app/src/main/java").mkdir(parents=True)
    (tmp_path / "app/src/main/kotlin").mkdir(parents=True)
    (tmp_path / "app/src/test/java").mkdir(parents=True)
    info = describe_project(str(tmp_path))
    app = mods(info)[":app"]
    assert info["build_dsl"] == "kotlin"
    assert app["plugins"] == ["application"]
    assert app["java"]["toolchain"] == "21"
    assert app["java"]["source_compatibility"] == "17"
    assert app["source_sets"] == {"main": ["java", "kotlin"], "test": ["java"]}
    assert mods(info)[":"]["plugins"] == ["java"]


def test_wrapper_and_gradlew_flags(tmp_path):
    write(tmp_path / "gradle/wrapper/gradle-wrapper.properties",
          "distributionUrl=https\\://services.gradle.org/distributions/gradle-7.6.4-all.zip\n")
    gw = write(tmp_path / "gradlew", "#!/bin/sh\n")
    gw.chmod(0o644)
    assert describe_project(str(tmp_path))["gradlew"]["executable"] is False
    gw.chmod(0o755)
    info = describe_project(str(tmp_path))
    assert info["gradlew"]["executable"] is True
    assert info["wrapper"]["version"] == "7.6.4"


def test_never_raises_on_garbage(tmp_path):
    write(tmp_path / "settings.gradle", "include '\n}}}{{ plugins {")
    write(tmp_path / "build.gradle", "plugins { id(\n\x00\xff")
    info = describe_project(str(tmp_path))
    assert isinstance(info["warnings"], list)
    assert describe_project(str(tmp_path / "missing"))["warnings"]


class _Task:
    def __init__(self, name):
        self.name = name


class _Info:
    tasks = [_Task("build"), _Task("test")]


class _Manager:
    def __init__(self):
        self.refreshed = False

    def get_project_info(self, d):
        return _Info() if os.path.isabs(d) else None

    def add_project(self, d):
        pass

    def update_project_tasks(self, d):
        self.refreshed = True
        return None


def test_cached_tasks_and_refresh(tmp_path):
    mgr = _Manager()
    assert describe_project(str(tmp_path), manager=mgr)["cached_tasks"] == ["build", "test"]
    assert mgr.refreshed is False
    describe_project(str(tmp_path), manager=mgr, refresh=True)
    assert mgr.refreshed is True
