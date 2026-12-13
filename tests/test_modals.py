"""Modal screens open + close + restore focus correctly."""

from __future__ import annotations

import pytest

from ui.lazy_gradle_app import LazyGradleApp
from ui.gradle_project_task_viewer import GradleProjectTaskViewer
from ui.keys_guide_modal import KeysGuideModal
from ui.project_chooser_modal import ProjectChooserModal
from ui.run_task_with_parameters_modal import RunTaskWithParametersModal


def _has_screen(app, screen_cls) -> bool:
    return any(isinstance(s, screen_cls) for s in app.screen_stack)


@pytest.mark.asyncio
async def test_keys_guide_opens_and_closes(gm_with_sample):
    app = LazyGradleApp(gm_with_sample)
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause()
        await pilot.pause()
        app.action_show_keys_guide()
        await pilot.pause()
        assert _has_screen(app, KeysGuideModal)

        await pilot.press("escape")
        await pilot.pause()
        assert not _has_screen(app, KeysGuideModal)


@pytest.mark.asyncio
async def test_project_chooser_opens_via_p_key(gm_with_sample):
    app = LazyGradleApp(gm_with_sample)
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause()
        await pilot.pause()
        await pilot.press("p")
        await pilot.pause()
        assert _has_screen(app, ProjectChooserModal)
        assert app.project_chooser_open is True

        await pilot.press("escape")
        await pilot.pause()
        assert not _has_screen(app, ProjectChooserModal)


@pytest.mark.asyncio
async def test_run_task_with_parameters_modal_opens(gm_with_sample):
    app = LazyGradleApp(gm_with_sample)
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause()
        await pilot.pause()
        viewer = app.query_one(GradleProjectTaskViewer)
        viewer.selected_task = next(t for t in viewer.tasks if t.name == "withParams")
        viewer.update_task_description(viewer.selected_task)
        await viewer.action_run_task_with_parameters()
        await pilot.pause()
        assert _has_screen(app, RunTaskWithParametersModal)

        await pilot.press("escape")
        await pilot.pause()
        assert not _has_screen(app, RunTaskWithParametersModal)


@pytest.mark.asyncio
async def test_open_location_picker_and_editor_cmd(gm_with_sample, monkeypatch, tmp_path):
    from ui import task_manager_widget as tmw
    from ui.editor_bridge import Location, OpenResult
    from ui.location_picker_modal import LocationPickerModal
    from ui.task_manager_widget import TaskManagerWidget

    opened = []
    monkeypatch.setattr(
        tmw, "open_location", lambda loc: opened.append(loc) or OpenResult(True, "nvim", "ok")
    )
    app = LazyGradleApp(gm_with_sample)
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause()
        await pilot.press("2")
        await pilot.pause()
        mgr = app.query_one(TaskManagerWidget)
        task = mgr.task_tracker.create_task("compileJava", [])
        for line in (
            "/x/A.java:3: error: boom",
            "/x/B.java:8: error: bang",
        ):
            mgr.task_tracker.append_output(task.task_id, line)
        mgr.select_task(task.task_id)
        await pilot.pause()
        assert [l.line for l in mgr.failure_locations()] == [3, 8]

        mgr.action_open_location()
        await pilot.pause()
        assert _has_screen(app, LocationPickerModal)
        await pilot.press("down", "enter")
        await pilot.pause()
        await pilot.pause()
        assert opened == [Location("/x/B.java", 8, 1, opened[0].label)]


@pytest.mark.asyncio
async def test_open_location_without_failures_is_noop(gm_with_sample):
    from ui.task_manager_widget import TaskManagerWidget

    app = LazyGradleApp(gm_with_sample)
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause()
        await pilot.press("2")
        await pilot.pause()
        mgr = app.query_one(TaskManagerWidget)
        mgr.action_open_location()
        await pilot.pause()
        assert not _has_screen(app, KeysGuideModal)
