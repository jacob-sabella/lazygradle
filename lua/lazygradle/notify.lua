local M = {}

function M.msg(text, level)
  vim.notify(text, level or vim.log.levels.INFO, { title = "LazyGradle" })
end

function M.error(text)
  M.msg(text, vim.log.levels.ERROR)
end

function M.warn(text)
  M.msg(text, vim.log.levels.WARN)
end

return M
