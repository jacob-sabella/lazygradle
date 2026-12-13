-- Tiny runner for headless Neovim specs. A spec is a Lua file returning function(S).
-- It records facts with S.fact(name, value); the Python side asserts on them, so a
-- failing expectation shows up as an ordinary pytest assertion with the real values.
local S = { facts = {}, notes = {}, args = {} }

local uv = vim.uv or vim.loop

function S.fact(name, value)
  S.facts[name] = value
end

--- Wait until pred() is truthy; raises with `what` on timeout.
function S.wait(ms, pred, what)
  if not vim.wait(ms, pred, 50) then
    error(("timed out after %dms waiting for %s"):format(ms, what or "condition"), 2)
  end
end

--- Wait for the run started by the last command to finish.
function S.wait_run(ms)
  local runner = require("lazygradle.runner")
  S.wait(ms or 180000, function()
    return not runner.is_running()
  end, "the Gradle run to finish")
  vim.wait(100) -- let scheduled notifications land
end

function S.statusline()
  return require("lazygradle").statusline()
end

function S.qf()
  local out = {}
  for _, item in ipairs(vim.fn.getqflist()) do
    out[#out + 1] = {
      file = item.bufnr > 0 and vim.api.nvim_buf_get_name(item.bufnr) or "",
      lnum = item.lnum,
      col = item.col,
      type = item.type,
      text = item.text,
    }
  end
  return out
end

function S.qf_window_open()
  for _, win in ipairs(vim.fn.getwininfo()) do
    if win.quickfix == 1 then
      return true
    end
  end
  return false
end

function S.diagnostics()
  local out = {}
  for _, d in ipairs(vim.diagnostic.get(nil)) do
    out[#out + 1] = {
      file = vim.api.nvim_buf_get_name(d.bufnr),
      lnum = d.lnum + 1,
      col = d.col + 1,
      severity = d.severity,
      message = d.message,
      source = d.source,
    }
  end
  return out
end

function S.floats()
  local n = 0
  for _, win in ipairs(vim.api.nvim_list_wins()) do
    if vim.api.nvim_win_get_config(win).relative ~= "" then
      n = n + 1
    end
  end
  return n
end

--- Notification messages recorded so far, optionally only those at `level`.
function S.messages(level)
  local out = {}
  for _, n in ipairs(S.notes) do
    if not level or n.level == level then
      out[#out + 1] = n.msg
    end
  end
  return out
end

function S.buffer_lines(buf)
  return vim.api.nvim_buf_get_lines(buf or 0, 0, -1, false)
end

function S.run(spec_path)
  local out_path = assert(vim.env.LAZYGRADLE_SPEC_OUT, "LAZYGRADLE_SPEC_OUT is not set")
  if vim.env.LAZYGRADLE_SPEC_ARGS then
    S.args = vim.json.decode(vim.env.LAZYGRADLE_SPEC_ARGS)
  end
  vim.notify = function(msg, level)
    S.notes[#S.notes + 1] = { msg = tostring(msg), level = level or vim.log.levels.INFO }
  end
  local ok, err = xpcall(function()
    dofile(spec_path)(S)
  end, debug.traceback)
  local doc = {
    ok = ok,
    error = not ok and tostring(err) or nil,
    facts = S.facts,
    notes = S.notes,
    errmsg = vim.v.errmsg,
    nvim = tostring(vim.version()),
  }
  local fd = assert(uv.fs_open(out_path, "w", 420))
  uv.fs_write(fd, vim.json.encode(doc))
  uv.fs_close(fd)
  vim.cmd("qa!")
end

return S
