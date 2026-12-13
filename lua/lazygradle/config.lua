local M = {}

M.defaults = {
  executable = "lazygradle",
  -- Float size as a fraction (0-1) of the editor, or absolute cells when > 1.
  float = { width = 0.9, height = 0.9, border = "rounded" },
  keymap = nil, -- e.g. "<leader>gg" to toggle the TUI
  diagnostics = true, -- publish failures with vim.diagnostic
  quickfix = { open_on_failure = true },
  notify = true, -- progress / summary notifications
  treesitter = false, -- resolve the test method with Treesitter instead of --line
}

M.options = vim.deepcopy(M.defaults)

function M.setup(opts)
  M.options = vim.tbl_deep_extend("force", vim.deepcopy(M.defaults), opts or {})
  return M.options
end

function M.get()
  return M.options
end

return M
