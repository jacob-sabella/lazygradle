-- A build that fails with exit code 3 or 4 is a failed build, not a policy refusal.
return function(S)
  vim.cmd.edit(S.args.file)
  local asked = 0
  vim.fn.confirm = function()
    asked = asked + 1
    return 2
  end
  local before = #S.notes
  vim.cmd("LazyGradleRun build")
  S.wait_run()
  S.fact("status", S.statusline())
  S.fact("asked", asked)
  S.fact("messages", vim.list_slice(S.messages(), before + 1))
end
