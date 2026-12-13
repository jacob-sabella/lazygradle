local config = require("lazygradle.config")
local root = require("lazygradle.root")
local runner = require("lazygradle.runner")
local notify = require("lazygradle.notify")

local M = {}

local METHOD_NODES = { method_declaration = true, function_declaration = true }

--- Optional Treesitter refinement; returns a method name or nil. Never errors.
function M.ts_method(bufnr)
  local ok, name = pcall(function()
    local node = vim.treesitter.get_node({ bufnr = bufnr })
    while node and not METHOD_NODES[node:type()] do
      node = node:parent()
    end
    if not node then
      return nil
    end
    local id = node:field("name")[1]
    if not id then
      return nil
    end
    return (vim.treesitter.get_node_text(id, bufnr):gsub("`", ""))
  end)
  return ok and name or nil
end

local function current_file()
  local file = vim.api.nvim_buf_get_name(0)
  if file == "" then
    notify.error("current buffer has no file")
    return nil
  end
  return file
end

local function run(target)
  local r = root.find(target.file)
  runner.execute(r, runner.test_spec(target), "test " .. vim.fn.fnamemodify(target.file, ":t"))
end

function M.nearest()
  local file = current_file()
  if not file then
    return
  end
  local target = { file = file, line = vim.api.nvim_win_get_cursor(0)[1] }
  if config.get().treesitter then
    target.method = M.ts_method(0)
  end
  run(target)
end

function M.file()
  local file = current_file()
  if file then
    run({ file = file })
  end
end

return M
