-- :LazyGradle float: open, hide, show again, and clean up when the TUI exits.
-- With args.force_termopen the Neovim 0.10 code path (termopen) is used.
return function(S)
  vim.o.columns = 140
  vim.o.lines = 45
  if S.args.force_termopen then
    local has = vim.fn.has
    vim.fn.has = function(feature)
      if feature == "nvim-0.11" then
        return 0
      end
      return has(feature)
    end
  end
  S.fact("termopen_exists", vim.fn.exists("*termopen") == 1)
  vim.cmd.edit(S.args.file)
  local editor_win = vim.api.nvim_get_current_win()
  local bufs_before = #vim.api.nvim_list_bufs()

  vim.cmd("LazyGradle")
  S.fact("open_floats", S.floats())
  S.fact("open_buftype", vim.bo.buftype)
  local term_buf = vim.api.nvim_get_current_buf()
  local job = vim.b[term_buf].terminal_job_id
  S.fact("has_job", type(job) == "number" and job > 0)
  local win = vim.api.nvim_get_current_win()
  local cfg = vim.api.nvim_win_get_config(win)
  S.fact("float_size", { width = cfg.width, height = cfg.height })

  local function screen()
    return table.concat(vim.api.nvim_buf_get_lines(term_buf, 0, -1, false), "\n")
  end
  S.wait(90000, function()
    return screen():find("Available Tasks", 1, true) and screen():find("compileJava", 1, true)
  end, "the TUI to draw its task list inside the float")
  S.fact("tui_shows_project", screen():find(S.args.project_name, 1, true) ~= nil)

  vim.cmd("LazyGradle")
  S.fact("hidden_floats", S.floats())
  S.fact("hidden_buf_alive", vim.api.nvim_buf_is_valid(term_buf))
  S.fact("back_in_editor", vim.api.nvim_get_current_win() == editor_win)

  vim.cmd("LazyGradle")
  S.fact("reopened_floats", S.floats())
  S.fact("reopened_same_buf", vim.api.nvim_get_current_buf() == term_buf)
  S.fact("bufs_while_open", #vim.api.nvim_list_bufs() - bufs_before)

  -- Ctrl-Q quits the TUI; the float and its buffer must go with it.
  vim.fn.chansend(job, "\17")
  S.wait(30000, function()
    return S.floats() == 0 and not vim.api.nvim_buf_is_valid(term_buf)
  end, "the float to close after the TUI exits")
  S.fact("closed_floats", S.floats())
  S.fact("bufs_after_exit", #vim.api.nvim_list_bufs() - bufs_before)

  -- A fresh toggle starts a new TUI.
  vim.cmd("LazyGradle")
  S.fact("second_start_floats", S.floats())
  S.fact("second_start_new_buf", vim.api.nvim_get_current_buf() ~= term_buf)
  vim.fn.jobstop(vim.b.terminal_job_id)
  S.wait(30000, function()
    return S.floats() == 0
  end, "the float to close after the job is stopped")
  S.fact("errors", S.messages(vim.log.levels.ERROR))
end
