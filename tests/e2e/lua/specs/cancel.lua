-- :LazyGradleCancel stops a long task; a second run is refused while one is in progress.
return function(S)
  vim.cmd.edit(S.args.file)
  vim.cmd("LazyGradleCancel")
  S.fact("cancel_idle_messages", S.messages())

  vim.cmd("LazyGradleRun slow")
  vim.wait(S.args.run_for_ms)
  S.fact("running_status", S.statusline())
  local before = #S.notes
  vim.cmd("LazyGradleRun hello")
  S.fact("second_run_messages", vim.list_slice(S.messages(), before + 1))

  vim.cmd("LazyGradleCancel")
  S.wait_run(60000)
  S.fact("cancelled_status", S.statusline())
  S.fact("warnings", S.messages(vim.log.levels.WARN))
  S.fact("qf", S.qf())
end
