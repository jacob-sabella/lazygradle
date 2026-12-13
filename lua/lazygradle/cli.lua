-- Thin async wrapper around the `lazygradle` JSON CLI.
local config = require("lazygradle.config")
local notify = require("lazygradle.notify")

local M = {}

M.EXIT_DENIED = 3
M.EXIT_CONFIRM = 4

--- Build an argv list. spec = { cmd = {...}, flags = {...}, passthrough = {...} }.
--- Gradle arguments go after `--`.
function M.argv(exe, root, spec)
  local argv = { exe }
  if root then
    vim.list_extend(argv, { "--project", root })
  end
  vim.list_extend(argv, spec.cmd)
  vim.list_extend(argv, spec.flags or {})
  if spec.passthrough and #spec.passthrough > 0 then
    argv[#argv + 1] = "--"
    vim.list_extend(argv, spec.passthrough)
  end
  return argv
end

--- Decode stdout as JSON. Returns table or nil, err.
function M.decode(stdout)
  if type(stdout) ~= "string" or stdout:match("^%s*$") then
    return nil, "empty output"
  end
  local ok, doc = pcall(vim.json.decode, stdout, { luanil = { object = true, array = true } })
  if not ok or type(doc) ~= "table" then
    return nil, "output is not JSON"
  end
  return doc
end

function M.available()
  return vim.fn.executable(config.get().executable) == 1
end

function M.missing_message()
  return ("executable '%s' not found; install lazygradle or set `executable` in setup()"):format(
    config.get().executable
  )
end

--- Start the CLI. `on_done(doc, code, stderr)` runs on the main loop; doc is nil when the
--- output was not JSON. Returns the vim.system handle, or nil when it could not start.
function M.start(root, spec, on_done)
  if not M.available() then
    notify.error(M.missing_message())
    return nil
  end
  local argv = M.argv(config.get().executable, root, spec)
  local ok, proc = pcall(vim.system, argv, { text = true, cwd = root }, function(res)
    vim.schedule(function()
      local doc = M.decode(res.stdout)
      on_done(doc, res.code, res.stderr or "")
    end)
  end)
  if not ok then
    notify.error("failed to start lazygradle: " .. tostring(proc))
    return nil
  end
  return proc
end

--- Convenience for read-only commands: calls cb(doc) on success, reports errors itself
--- and then calls on_fail() (if given), including when the CLI could not be started.
function M.query(root, cmd, cb, on_fail)
  local proc = M.start(root, { cmd = cmd, flags = { "--json" } }, function(doc, code, stderr)
    if not doc then
      notify.error(("lazygradle %s: no JSON output (exit %d) %s"):format(cmd[1], code, vim.trim(stderr)))
    elseif doc.error then
      notify.error(("lazygradle %s: %s"):format(cmd[1], doc.error))
    else
      return cb(doc)
    end
    if on_fail then
      on_fail()
    end
  end)
  if not proc and on_fail then
    on_fail()
  end
  return proc
end

return M
