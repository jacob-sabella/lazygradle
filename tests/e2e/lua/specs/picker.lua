-- :LazyGradleTasks through vim.ui.select (stubbed the way Telescope or fzf-lua replace it).
return function(S)
  vim.cmd.edit(S.args.file)
  local seen
  vim.ui.select = function(items, opts, on_choice)
    seen = { prompt = opts.prompt, labels = vim.tbl_map(opts.format_item, items) }
    for _, item in ipairs(items) do
      if item.task == S.args.pick and not item.saved then
        return on_choice(item)
      end
    end
    on_choice(nil)
  end
  vim.cmd("LazyGradleTasks")
  S.wait(60000, function()
    return seen ~= nil
  end, "the picker to open")
  S.fact("prompt", seen.prompt)
  S.fact("labels", seen.labels)
  S.wait_run()
  S.fact("status", S.statusline())
  S.fact("messages", S.messages())

  -- Dismissing the picker runs nothing.
  seen = nil
  vim.ui.select = function(items, _, on_choice)
    seen = { count = #items }
    on_choice(nil)
  end
  local before = #S.notes
  vim.cmd("LazyGradleTasks")
  S.wait(60000, function()
    return seen ~= nil
  end, "the picker to open again")
  vim.wait(300)
  S.fact("dismiss_running", require("lazygradle.runner").is_running())
  S.fact("dismiss_messages", vim.list_slice(S.messages(), before + 1))
end
