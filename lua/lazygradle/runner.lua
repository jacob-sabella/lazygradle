-- Runs `lazygradle run|test --json` asynchronously and reports the result.
local config = require("lazygradle.config")
local cli = require("lazygradle.cli")
local notify = require("lazygradle.notify")
local quickfix = require("lazygradle.quickfix")
local diagnostics = require("lazygradle.diagnostics")
local statusline = require("lazygradle.statusline")

local M = {}

M.state = { phase = "idle" }
M.last_spec = nil -- { root, label, spec }
M.last_run_id = nil
M.last_root = nil
local proc = nil

local function set_state(s)
  M.state = s
  vim.schedule(function()
    pcall(vim.cmd, "redrawstatus")
  end)
end

function M.statusline()
  return statusline.text(M.state)
end

function M.is_running()
  return proc ~= nil
end

--- Build the spec for `run`.
function M.run_spec(task, args, extra_flags)
  local flags = { "--json" }
  vim.list_extend(flags, extra_flags or {})
  return { cmd = { "run", task }, flags = flags, passthrough = args or {} }
end

--- Build the spec for `test`. target = { file, line?, method? }
function M.test_spec(target)
  local flags = { "--file", target.file }
  if target.method then
    vim.list_extend(flags, { "--method", target.method })
  elseif target.line then
    vim.list_extend(flags, { "--line", tostring(target.line) })
  end
  flags[#flags + 1] = "--json"
  return { cmd = { "test" }, flags = flags, passthrough = {} }
end

local function with_yes(spec)
  local copy = vim.deepcopy(spec)
  table.insert(copy.flags, "--yes")
  return copy
end

--- One-line summary of a run result.
function M.summary(doc)
  local f = doc.failures
  local text = type(f) == "table" and f.summary or nil
  if text and text ~= vim.NIL then
    return text
  end
  return ("%s: %s"):format(doc.task or "run", doc.status or "finished")
end

function M.finish(doc, root, label)
  local failures = doc.failures
  local failed = doc.status ~= "success"
  M.last_run_id = doc.run_id
  M.last_root = root
  set_state({
    phase = "done",
    task = doc.task,
    status = doc.status,
    errors = quickfix.error_count(failures),
  })
  if failed and type(failures) == "table" then
    local items = quickfix.items(failures)
    quickfix.apply(failures, "LazyGradle " .. label, config.get().quickfix.open_on_failure)
    if config.get().diagnostics then
      diagnostics.publish(items)
    end
  elseif not failed then
    -- Drop our own stale errors; leave a quickfix list owned by something else alone.
    local title = vim.fn.getqflist({ title = 0 }).title or ""
    if title:find("^LazyGradle") then
      vim.fn.setqflist({}, "r", { title = "LazyGradle " .. label, items = {} })
      vim.cmd("cclose")
    end
  end
  notify.msg(M.summary(doc), failed and vim.log.levels.ERROR or vim.log.levels.INFO)
end

local function refused(doc, code, spec, root, label, yes)
  if doc.status == "confirmation_required" and not yes then
    local why = doc.error or "this run needs confirmation"
    if vim.fn.confirm(why .. "\nRun anyway?", "&Yes\n&No", 2, "Question") == 1 then
      return M.execute(root, with_yes(spec), label, true)
    end
    set_state({ phase = "idle" })
    return
  end
  set_state({ phase = "idle" })
  notify.error(doc.error or "run refused by policy")
end

--- Start a run. Only one run at a time.
function M.execute(root, spec, label, yes)
  if proc then
    return notify.warn("a Gradle run is already in progress (:LazyGradleCancel)")
  end
  if not root then
    return notify.error("no Gradle project found for this buffer")
  end
  local remembered = vim.deepcopy(spec)
  if yes then
    table.remove(remembered.flags) -- do not remember the --yes added by a confirm
  end
  M.last_spec = { root = root, label = label, spec = remembered }
  if config.get().diagnostics then
    diagnostics.clear()
  end
  set_state({ phase = "running", task = label })
  if config.get().notify then
    notify.msg("running " .. label .. " ...")
  end
  proc = cli.start(root, spec, function(doc, code, stderr)
    proc = nil
    if not doc then
      set_state({ phase = "idle" })
      return notify.error(("%s: no JSON output (exit %d) %s"):format(label, code, vim.trim(stderr)))
    end
    -- Go by the status, not the exit code alone: an exit code can come from elsewhere.
    if doc.status == "denied" or doc.status == "confirmation_required" then
      return refused(doc, code, spec, root, label, yes)
    end
    if doc.error and not doc.status then
      set_state({ phase = "idle" })
      return notify.error(doc.error)
    end
    if code == 130 or doc.status == "cancelled" then
      set_state({ phase = "done", task = label, status = "cancelled" })
      return notify.warn(label .. " cancelled")
    end
    M.finish(doc, root, label)
  end)
  if not proc then
    set_state({ phase = "idle" })
  end
end

function M.cancel()
  if not proc then
    return notify.warn("no Gradle run in progress")
  end
  proc:kill(2) -- SIGINT: the CLI marks the run cancelled and exits 130
end

function M.rerun()
  if not M.last_spec then
    return notify.warn("nothing to re-run yet")
  end
  local l = M.last_spec
  M.execute(l.root, l.spec, l.label)
end

--- Load failures of the latest run into quickfix/diagnostics.
function M.reload_failures(root)
  cli.query(root, { "failures" }, function(doc)
    local f = doc.failures
    local items = quickfix.items(f)
    quickfix.apply(f, "LazyGradle failures", true)
    if config.get().diagnostics then
      diagnostics.publish(items)
    end
    notify.msg(#items == 0 and "no failures in the latest run" or (#items .. " failure(s) loaded"))
  end)
end

function M.open_output(root, run_id)
  cli.query(root, { "output", run_id }, function(doc)
    local buf = vim.api.nvim_create_buf(false, true)
    vim.bo[buf].buftype = "nofile"
    vim.bo[buf].bufhidden = "wipe"
    vim.api.nvim_buf_set_lines(buf, 0, -1, false, doc.lines or {})
    vim.bo[buf].modifiable = false
    pcall(vim.api.nvim_buf_set_name, buf, "lazygradle://" .. run_id)
    vim.cmd("botright split")
    vim.api.nvim_win_set_buf(0, buf)
  end)
end

return M
