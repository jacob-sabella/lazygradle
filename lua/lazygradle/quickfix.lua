-- Failure JSON -> quickfix items. Pure apart from `apply`.
local M = {}

local function nz(v)
  if v == nil or v == vim.NIL then
    return nil
  end
  return v
end

function M.items(failures)
  local items = {}
  if type(failures) ~= "table" then
    return items
  end
  for _, e in ipairs(nz(failures.compile_errors) or {}) do
    items[#items + 1] = {
      filename = nz(e.file),
      lnum = nz(e.line) or 0,
      col = nz(e.column) or 0,
      text = nz(e.message) or "",
      type = (nz(e.severity) == "warning") and "W" or "E",
    }
  end
  for _, t in ipairs(nz(failures.test_failures) or {}) do
    local name = table.concat({ nz(t.class) or "", nz(t.method) or "" }, ".")
    local msg = nz(t.message) or ""
    items[#items + 1] = {
      filename = nz(t.file),
      lnum = nz(t.line) or 0,
      col = 0,
      text = (name ~= "." and name .. ": " or "") .. msg,
      type = "E",
    }
  end
  return items
end

--- Number of error-level problems (compile errors, test failures).
function M.error_count(failures)
  local n = 0
  if type(failures) ~= "table" then
    return 0
  end
  for _, e in ipairs(nz(failures.compile_errors) or {}) do
    if nz(e.severity) ~= "warning" then
      n = n + 1
    end
  end
  return n + #(nz(failures.test_failures) or {})
end

function M.apply(failures, title, open)
  local items = M.items(failures)
  vim.fn.setqflist({}, " ", { title = title, items = items })
  if open and #items > 0 then
    -- Show the list but leave the cursor in the window the user was editing in.
    local win = vim.api.nvim_get_current_win()
    vim.cmd("botright copen")
    if vim.api.nvim_win_is_valid(win) then
      vim.api.nvim_set_current_win(win)
    end
  end
  return #items
end

return M
