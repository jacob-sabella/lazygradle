-- Floating terminal running the TUI.
local config = require("lazygradle.config")
local cli = require("lazygradle.cli")
local notify = require("lazygradle.notify")

local M = {}
local term = { buf = nil, win = nil, job = nil }

local function size(frac, total)
  if frac <= 1 then
    return math.max(math.floor(total * frac), 10)
  end
  return math.min(math.floor(frac), total)
end

--- Pure geometry for a centred float.
function M.geometry(opts, columns, lines)
  local w = size(opts.width, columns)
  local h = size(opts.height, lines - 2)
  return {
    width = w,
    height = h,
    col = math.floor((columns - w) / 2),
    row = math.floor((lines - 2 - h) / 2),
  }
end

local function win_open()
  return term.win and vim.api.nvim_win_is_valid(term.win)
end

local function show()
  local o = config.get().float
  local g = M.geometry(o, vim.o.columns, vim.o.lines)
  term.win = vim.api.nvim_open_win(term.buf, true, {
    relative = "editor",
    width = g.width,
    height = g.height,
    col = g.col,
    row = g.row,
    style = "minimal",
    border = o.border,
  })
  vim.cmd.startinsert()
end

local function hide()
  if win_open() then
    vim.api.nvim_win_close(term.win, true)
  end
  term.win = nil
end

M.hide = hide

--- Start `cmd` in the current buffer as a terminal job. jobstart's `term` option only
--- exists from Neovim 0.11 (0.10 silently ignores it), so 0.10 uses termopen().
local function start_terminal(cmd, opts)
  if vim.fn.has("nvim-0.11") == 1 then
    return vim.fn.jobstart(cmd, vim.tbl_extend("force", opts, { term = true }))
  end
  return vim.fn.termopen(cmd, opts)
end

function M.toggle(root)
  if win_open() then
    return hide()
  end
  if term.buf and vim.api.nvim_buf_is_valid(term.buf) and term.job then
    return show()
  end
  if not cli.available() then
    return notify.error(cli.missing_message())
  end
  if not root then
    return notify.error("no Gradle project found for this buffer")
  end
  term.buf = vim.api.nvim_create_buf(false, true)
  show()
  local buf = term.buf
  vim.keymap.set("n", "q", hide, { buffer = buf, desc = "Hide LazyGradle" })
  term.job = start_terminal({ config.get().executable, "--project", root }, {
    on_exit = function()
      vim.schedule(function()
        hide()
        if vim.api.nvim_buf_is_valid(buf) then
          vim.api.nvim_buf_delete(buf, { force = true })
        end
        term = { buf = nil, win = nil, job = nil }
      end)
    end,
  })
  if term.job <= 0 then
    hide()
    if vim.api.nvim_buf_is_valid(buf) then
      vim.api.nvim_buf_delete(buf, { force = true })
    end
    term = { buf = nil, win = nil, job = nil }
    notify.error("failed to start the lazygradle terminal")
  end
end

return M
