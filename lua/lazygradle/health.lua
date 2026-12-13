local config = require("lazygradle.config")
local root = require("lazygradle.root")

local M = {}

function M.check()
  vim.health.start("lazygradle")
  if vim.fn.has("nvim-0.10") == 1 then
    vim.health.ok("Neovim 0.10+")
  else
    vim.health.error("Neovim 0.10+ is required")
  end
  local exe = config.get().executable
  if vim.fn.executable(exe) ~= 1 then
    vim.health.error(("executable '%s' not found in PATH"):format(exe), { "pip install lazygradle", "or set `executable` in setup()" })
    return
  end
  vim.health.ok(("executable: %s"):format(vim.fn.exepath(exe)))
  local ver = vim.system({ exe, "--version" }, { text = true }):wait()
  local line = vim.trim((ver.stdout or "") .. (ver.stderr or ""))
  if ver.code == 0 and line ~= "" then
    vim.health.ok("version: " .. line)
  else
    vim.health.info("version: unknown (`lazygradle --version` failed)")
  end
  local r = root.for_buf(0)
  local res = vim.system({ exe, "--json", "projects" }, { text = true }):wait()
  local ok, doc = pcall(vim.json.decode, res.stdout or "")
  if res.code == 0 and ok and type(doc) == "table" then
    vim.health.ok("JSON CLI responds (" .. #doc .. " known project(s))")
  else
    vim.health.error("`lazygradle --json projects` did not return JSON (exit " .. tostring(res.code) .. ")")
  end
  if r then
    vim.health.ok("project root: " .. r)
  else
    vim.health.warn("no Gradle root detected for the current buffer")
  end
end

return M
