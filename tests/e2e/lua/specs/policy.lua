-- A task the policy wants confirmed: answering No runs nothing, Yes runs it once.
return function(S)
  vim.cmd.edit(S.args.file)
  local asked = {}
  local answer = 2
  vim.fn.confirm = function(msg)
    asked[#asked + 1] = msg
    return answer
  end

  vim.cmd("LazyGradleRun publish")
  S.wait_run()
  S.fact("declined_status", S.statusline())
  S.fact("declined_run_id", require("lazygradle.runner").last_run_id)

  answer = 1
  vim.cmd("LazyGradleRun publish")
  S.wait_run()
  S.fact("accepted_status", S.statusline())
  S.fact("asked", vim.deepcopy(asked))

  vim.cmd("LazyGradleOutput")
  S.wait(15000, function()
    return vim.api.nvim_buf_get_name(0):find("^lazygradle://") ~= nil
  end, "the output buffer")
  S.fact("output", S.buffer_lines())
  vim.cmd("close")

  -- :LazyGradleLast must ask again: the confirmation is not remembered.
  answer = 2
  vim.cmd("LazyGradleLast")
  S.wait_run()
  S.fact("asked_after_last", #asked)

  -- A denied task is refused outright.
  local before = #S.notes
  vim.cmd("LazyGradleRun hello")
  S.wait_run()
  S.fact("denied_messages", vim.list_slice(S.messages(vim.log.levels.ERROR), 1))
  S.fact("denied_new", #S.notes - before)
end
