-- Gradle root detection. `pick` is pure so it can be tested without Neovim.
local M = {}

local SETTINGS = { "settings.gradle", "settings.gradle.kts" }
local OTHER = { "gradlew", "build.gradle", "build.gradle.kts" }

local function has_any(dir, names, exists)
  for _, n in ipairs(names) do
    if exists(dir .. "/" .. n) then
      return true
    end
  end
  return false
end

--- `dirs` is ordered innermost to outermost. Prefer the outermost directory with a
--- settings file; otherwise the innermost one with gradlew or a build file.
function M.pick(dirs, exists)
  local best
  for _, d in ipairs(dirs) do
    if has_any(d, SETTINGS, exists) then
      best = d
    end
  end
  if best then
    return best
  end
  for _, d in ipairs(dirs) do
    if has_any(d, OTHER, exists) then
      return d
    end
  end
  return nil
end

local function exists(path)
  return vim.uv.fs_stat(path) ~= nil
end

function M.find(path)
  local start = path
  if start == nil or start == "" then
    start = vim.uv.cwd()
  elseif not vim.uv.fs_stat(start) or vim.fn.isdirectory(start) ~= 1 then
    start = vim.fs.dirname(start)
  end
  local dirs = { start }
  for p in vim.fs.parents(start) do
    dirs[#dirs + 1] = p
  end
  return M.pick(dirs, exists)
end

--- Pure: the file path of a buffer, or nil for buffers without one (quickfix, help,
--- terminal and other special buffers, and `scheme://` names).
function M.buf_path(name, buftype)
  if name == nil or name == "" or (buftype ~= nil and buftype ~= "") or name:match("^%a[%w+.-]*://") then
    return nil
  end
  return name
end

--- Root for a buffer: from its file, else from the cwd, else the root of the last run.
function M.for_buf(bufnr)
  bufnr = bufnr or 0
  local path = M.buf_path(vim.api.nvim_buf_get_name(bufnr), vim.bo[bufnr].buftype)
  local found = M.find(path) -- nil path: search from the cwd
  if not found and path then
    found = M.find(nil)
  end
  if not found then
    local runner = package.loaded["lazygradle.runner"]
    found = runner and runner.last_root or nil
  end
  return found
end

return M
