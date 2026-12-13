-- :checkhealth lazygradle, with a working executable and with a missing one.
return function(S)
  vim.cmd.edit(S.args.file)
  local function health()
    vim.cmd("checkhealth lazygradle")
    vim.wait(4000, function()
      return table.concat(S.buffer_lines(), "\n"):find("project root") ~= nil
    end, 100)
    local lines = vim.tbl_filter(function(l)
      return l ~= ""
    end, S.buffer_lines())
    vim.cmd("bwipeout!")
    return lines
  end
  S.fact("healthy", health())

  require("lazygradle").setup({ executable = "lazygradle-is-not-installed" })
  S.fact("broken", health())
  vim.cmd("LazyGradleRun hello")
  S.wait_run()
  vim.cmd("LazyGradle")
  S.fact("missing_errors", S.messages(vim.log.levels.ERROR))
  S.fact("missing_floats", S.floats())
  S.fact("missing_status", S.statusline())
end
