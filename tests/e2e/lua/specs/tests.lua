-- :LazyGradleTestNearest and :LazyGradleTestFile against real JUnit tests.
return function(S)
  vim.cmd.edit(S.args.file)

  vim.api.nvim_win_set_cursor(0, { S.args.failing_line, 0 })
  vim.cmd("LazyGradleTestNearest")
  S.wait_run()
  S.fact("nearest_fail_status", S.statusline())
  S.fact("nearest_fail_qf", S.qf())
  S.fact("nearest_fail_diagnostics", S.diagnostics())

  vim.api.nvim_win_set_cursor(0, { S.args.passing_line, 0 })
  vim.cmd("LazyGradleTestNearest")
  S.wait_run()
  S.fact("nearest_pass_status", S.statusline())
  S.fact("nearest_pass_qf", S.qf())

  vim.cmd("LazyGradleTestFile")
  S.wait_run()
  S.fact("file_status", S.statusline())
  S.fact("file_qf", S.qf())

  -- A source file that is not a test is refused with a message, not a run.
  vim.cmd.edit(S.args.main_file)
  local before = #S.notes
  vim.cmd("LazyGradleTestFile")
  S.wait_run()
  S.fact("non_test_messages", vim.list_slice(S.messages(), before + 1))
end
