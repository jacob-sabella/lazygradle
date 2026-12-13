-- Outside any Gradle project every command reports that instead of failing oddly.
return function(S)
  vim.cmd.edit(S.args.file)
  for _, command in ipairs({ "LazyGradleRun build", "LazyGradleTasks", "LazyGradle", "LazyGradleTestFile", "LazyGradleLast", "LazyGradleOutput" }) do
    local before = #S.notes
    local ok, err = pcall(vim.cmd, command)
    vim.wait(300)
    S.fact(command, { ok = ok, err = not ok and tostring(err) or nil, messages = vim.list_slice(S.messages(), before + 1) })
  end
  S.fact("floats", S.floats())
  S.fact("running", require("lazygradle.runner").is_running())
end
