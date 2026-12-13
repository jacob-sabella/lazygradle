-- LazyGradle: commands. All logic lives in lua/lazygradle/.
if vim.g.loaded_lazygradle then
  return
end
vim.g.loaded_lazygradle = true

if vim.fn.has("nvim-0.10") ~= 1 then
  vim.notify("lazygradle.nvim requires Neovim 0.10+", vim.log.levels.ERROR, { title = "LazyGradle" })
  return
end

local function lg()
  return require("lazygradle")
end

local cmd = vim.api.nvim_create_user_command

cmd("LazyGradle", function()
  lg().toggle()
end, { desc = "Toggle the LazyGradle TUI in a floating terminal" })

cmd("LazyGradleRun", function(o)
  lg().run(o.fargs)
end, {
  nargs = "+",
  desc = "Run a Gradle task and collect failures",
  complete = function(arglead, cmdline)
    return lg().complete_tasks(arglead, cmdline)
  end,
})

cmd("LazyGradleTasks", function()
  lg().pick()
end, { desc = "Pick a Gradle task to run" })

cmd("LazyGradleTestNearest", function()
  lg().test_nearest()
end, { desc = "Run the test under the cursor" })

cmd("LazyGradleTestFile", function()
  lg().test_file()
end, { desc = "Run the tests in the current file" })

cmd("LazyGradleLast", function()
  lg().last()
end, { desc = "Re-run the last LazyGradle invocation" })

cmd("LazyGradleCancel", function()
  lg().cancel()
end, { desc = "Cancel the running Gradle invocation" })

cmd("LazyGradleOutput", function()
  lg().output()
end, { desc = "Open the last run's output in a scratch buffer" })

cmd("LazyGradleFailures", function()
  lg().failures()
end, { desc = "Reload the quickfix list from the latest run's failures" })
