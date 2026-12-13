-- :LazyGradleRun on a project with two compile errors, then the follow-up commands.
return function(S)
  vim.cmd.edit(S.args.file)
  S.fact("commands", vim.tbl_filter(function(name)
    return name:find("^LazyGradle") ~= nil
  end, vim.tbl_keys(vim.api.nvim_get_commands({}))))

  -- Completion loads the task list on the first <Tab> and answers on the second.
  S.fact("completion_cold", vim.fn.getcompletion("LazyGradleRun compile", "cmdline"))
  S.wait(60000, function()
    return #vim.fn.getcompletion("LazyGradleRun compile", "cmdline") > 0
  end, "task completion")
  S.fact("completion_warm", vim.fn.getcompletion("LazyGradleRun compile", "cmdline"))

  vim.cmd("LazyGradleRun compileJava")
  S.fact("status_while_running", S.statusline())
  S.wait_run()
  S.fact("fail_status", S.statusline())
  S.fact("fail_qf", S.qf())
  S.fact("fail_qf_open", S.qf_window_open())
  S.fact("focus_stays_in_file", vim.api.nvim_buf_get_name(0) == S.args.file)
  S.fact("fail_diagnostics", S.diagnostics())
  S.fact("fail_errors", S.messages(vim.log.levels.ERROR))

  vim.cmd("LazyGradleOutput")
  S.wait(15000, function()
    return vim.api.nvim_buf_get_name(0):find("^lazygradle://") ~= nil
  end, "the output buffer")
  S.fact("output_lines", S.buffer_lines())
  S.fact("output_buftype", vim.bo.buftype)
  S.fact("output_modifiable", vim.bo.modifiable)
  vim.cmd("close")

  -- Same failures again, from the run store instead of a fresh run.
  vim.fn.setqflist({}, "r", { title = "LazyGradle stale", items = {} })
  vim.cmd("LazyGradleFailures")
  S.wait(15000, function()
    return #vim.fn.getqflist() > 0
  end, "failures to reload")
  S.fact("reloaded_qf", S.qf())

  vim.cmd("LazyGradleRun hello")
  S.wait_run()
  S.fact("ok_status", S.statusline())
  S.fact("ok_qf", S.qf())
  S.fact("ok_qf_open", S.qf_window_open())
  S.fact("ok_diagnostics", S.diagnostics())

  vim.cmd("LazyGradleLast")
  S.wait_run()
  S.fact("last_status", S.statusline())
  S.fact("infos", S.messages(vim.log.levels.INFO))
end
