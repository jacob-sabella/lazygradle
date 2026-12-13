local config = require("lazygradle.config")

local M = {}

function M.setup(opts)
  config.setup(opts)
  local key = config.get().keymap
  if key then
    vim.keymap.set("n", key, M.toggle, { desc = "LazyGradle" })
  end
end

local function root()
  return require("lazygradle.root").for_buf(0)
end

function M.toggle()
  require("lazygradle.float").toggle(root())
end

--- args = { task, gradle args... }
function M.run(args)
  local runner = require("lazygradle.runner")
  local task = args[1]
  local rest = vim.list_slice(args, 2)
  if rest[1] == "--" then
    table.remove(rest, 1)
  end
  runner.execute(root(), runner.run_spec(task, rest), task)
end

function M.complete_tasks(arglead, cmdline)
  local r = root()
  if not r then
    return {}
  end
  -- Only the first argument (the task) is completed.
  local words = vim.split(vim.trim(cmdline), "%s+")
  if #words > 2 or (#words == 2 and arglead == "") then
    return {}
  end
  local tasks = require("lazygradle.tasks")
  local c = tasks.cached(r)
  if not c then
    tasks.load(r) -- async; completes on the next <Tab>
    return {}
  end
  return tasks.filter(c.names, arglead)
end

function M.pick()
  require("lazygradle.picker").open(root())
end

function M.test_nearest()
  require("lazygradle.test").nearest()
end

function M.test_file()
  require("lazygradle.test").file()
end

function M.last()
  require("lazygradle.runner").rerun()
end

function M.cancel()
  require("lazygradle.runner").cancel()
end

function M.output()
  local runner = require("lazygradle.runner")
  if not runner.last_run_id then
    return require("lazygradle.notify").warn("no run in this session yet")
  end
  runner.open_output(runner.last_root or root(), runner.last_run_id)
end

function M.failures()
  require("lazygradle.runner").reload_failures(root())
end

--- Pure: the window to edit in. `wins` in tabpage order, `is_float(win)` -> bool.
--- Prefers `current` and then `previous` when they are normal windows.
function M.pick_edit_window(wins, is_float, current, previous)
  for _, w in ipairs({ current, previous }) do
    if w and not is_float(w) then
      for _, x in ipairs(wins) do
        if x == w then
          return w
        end
      end
    end
  end
  for _, w in ipairs(wins) do
    if not is_float(w) then
      return w
    end
  end
  return nil
end

--- Open `file` at `line`/`col` (1-based) in a normal window, hiding the TUI float first.
--- Called by the TUI's open-in-editor action through `nvim --remote-expr`.
function M.open_location(file, line, col)
  require("lazygradle.float").hide()
  local function is_float(w)
    return vim.api.nvim_win_get_config(w).relative ~= ""
  end
  local prev = vim.fn.win_getid(vim.fn.winnr("#"))
  local win = M.pick_edit_window(vim.api.nvim_tabpage_list_wins(0), is_float,
    vim.api.nvim_get_current_win(), prev ~= 0 and prev or nil)
  if win then
    vim.api.nvim_set_current_win(win)
  else
    vim.cmd("botright new")
  end
  vim.cmd("stopinsert")
  vim.cmd("edit " .. vim.fn.fnameescape(file))
  local last = vim.api.nvim_buf_line_count(0)
  local row = math.max(1, math.min(tonumber(line) or 1, last))
  pcall(vim.api.nvim_win_set_cursor, 0, { row, math.max(0, (tonumber(col) or 1) - 1) })
end

function M.statusline()
  return require("lazygradle.runner").statusline()
end

return M
