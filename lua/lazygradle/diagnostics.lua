-- Publish failures as vim.diagnostic entries in the 'lazygradle' namespace.
local M = {}

local ns

local function namespace()
  ns = ns or vim.api.nvim_create_namespace("lazygradle")
  return ns
end

--- Group quickfix-style items by filename into 0-based diagnostics.
function M.group(items)
  local by_file = {}
  local sev = vim.diagnostic and vim.diagnostic.severity or { ERROR = 1, WARN = 2 }
  for _, it in ipairs(items) do
    if it.filename and it.filename ~= "" and it.lnum and it.lnum > 0 then
      local list = by_file[it.filename] or {}
      by_file[it.filename] = list
      local col = math.max((it.col or 0) - 1, 0)
      list[#list + 1] = {
        lnum = it.lnum - 1,
        col = col,
        message = it.text,
        severity = it.type == "W" and sev.WARN or sev.ERROR,
        source = "lazygradle",
      }
    end
  end
  return by_file
end

function M.clear()
  vim.diagnostic.reset(namespace())
end

function M.publish(items)
  M.clear()
  for file, diags in pairs(M.group(items)) do
    local bufnr = vim.fn.bufadd(file)
    vim.diagnostic.set(namespace(), bufnr, diags)
  end
end

return M
