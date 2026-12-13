-- Plain LuaJIT harness: stubs the minimal `vim` surface and tests the pure logic.
-- Run from the repo root: luajit tests/nvim/run.lua
-- Nothing here exercises a real Neovim.
package.path = "./lua/?.lua;./lua/?/init.lua;" .. package.path

local NIL = setmetatable({}, { __tostring = function() return "vim.NIL" end })
vim = {
  NIL = NIL,
  log = { levels = { INFO = 2, WARN = 3, ERROR = 4 } },
  diagnostic = { severity = { ERROR = 1, WARN = 2 } },
  deepcopy = function(t)
    if type(t) ~= "table" then return t end
    local o = {}
    for k, v in pairs(t) do o[k] = vim.deepcopy(v) end
    return o
  end,
  list_extend = function(a, b) for _, v in ipairs(b) do a[#a + 1] = v end return a end,
  startswith = function(s, p) return s:sub(1, #p) == p end,
  tbl_deep_extend = function(_, a, b)
    local function merge(x, y)
      for k, v in pairs(y) do
        if type(v) == "table" and type(x[k]) == "table" then merge(x[k], v) else x[k] = v end
      end
      return x
    end
    return merge(a, b)
  end,
}

local fails, total = 0, 0
local function eq(a, b, name)
  total = total + 1
  local function ser(v)
    if type(v) ~= "table" then return tostring(v) end
    local keys = {}
    for k in pairs(v) do keys[#keys + 1] = k end
    table.sort(keys, function(x, y) return tostring(x) < tostring(y) end)
    local parts = {}
    for _, k in ipairs(keys) do parts[#parts + 1] = tostring(k) .. "=" .. ser(v[k]) end
    return "{" .. table.concat(parts, ",") .. "}"
  end
  if ser(a) ~= ser(b) then
    fails = fails + 1
    print("FAIL " .. name .. "\n  got:  " .. ser(a) .. "\n  want: " .. ser(b))
  end
end

-- root.pick
local root = require("lazygradle.root")
local function fs(set) return function(p) return set[p] == true end end
eq(root.pick({ "/a/b/c", "/a/b", "/a" }, fs({ ["/a/b/c/settings.gradle"] = true, ["/a/settings.gradle.kts"] = true })), "/a", "outermost settings")
eq(root.pick({ "/a/b", "/a" }, fs({ ["/a/b/build.gradle"] = true, ["/a/gradlew"] = true })), "/a/b", "innermost fallback")
eq(root.pick({ "/a/b", "/a" }, fs({ ["/a/b/build.gradle"] = true, ["/a/settings.gradle"] = true })), "/a", "settings beats build")
eq(root.pick({ "/a" }, fs({})), nil, "no root")

-- cli.argv
local cli = require("lazygradle.cli")
eq(cli.argv("lg", "/p", { cmd = { "run", "build" }, flags = { "--json" }, passthrough = { "-Pfoo=1" } }),
  { "lg", "--project", "/p", "run", "build", "--json", "--", "-Pfoo=1" }, "argv run")
eq(cli.argv("lg", nil, { cmd = { "tasks" }, flags = { "--json" } }), { "lg", "tasks", "--json" }, "argv no root")

-- cli.decode (vim.json stub)
vim.json = { decode = function(s) if s:sub(1, 1) == "{" then return { ok = true } end error("bad") end }
eq(select(1, cli.decode('{"a":1}')), { ok = true }, "decode ok")
eq(select(2, cli.decode("hello")), "output is not JSON", "decode non-json")
eq(select(2, cli.decode("")), "empty output", "decode empty")

-- runner specs
vim.fn = { executable = function() return 1 end }
local runner = require("lazygradle.runner")
eq(runner.run_spec("test", { "-i" }), { cmd = { "run", "test" }, flags = { "--json" }, passthrough = { "-i" } }, "run_spec")
eq(runner.test_spec({ file = "/x/A.java", line = 12 }).flags, { "--file", "/x/A.java", "--line", "12", "--json" }, "test_spec line")
eq(runner.test_spec({ file = "/x/A.java", line = 12, method = "foo" }).flags, { "--file", "/x/A.java", "--method", "foo", "--json" }, "test_spec method")
eq(runner.test_spec({ file = "/x/A.java" }).flags, { "--file", "/x/A.java", "--json" }, "test_spec file")
eq(runner.summary({ failures = { summary = "BUILD FAILED" } }), "BUILD FAILED", "summary")
eq(runner.summary({ task = "build", status = "failed", failures = NIL }), "build: failed", "summary fallback")

-- quickfix
local qf = require("lazygradle.quickfix")
local failures = {
  compile_errors = {
    { file = "/p/A.java", line = 3, column = 5, severity = "error", message = "oops" },
    { file = "/p/B.kt", line = 7, column = NIL, severity = "warning", message = "meh" },
  },
  test_failures = {
    { class = "FooTest", method = "bar", message = "expected 1", file = "/p/FooTest.java", line = 9 },
    { class = "BazTest", method = "q", message = NIL, file = NIL, line = NIL },
  },
}
local items = qf.items(failures)
eq(#items, 4, "qf count")
eq(items[1], { filename = "/p/A.java", lnum = 3, col = 5, text = "oops", type = "E" }, "qf compile error")
eq(items[2], { filename = "/p/B.kt", lnum = 7, col = 0, text = "meh", type = "W" }, "qf warning")
eq(items[3], { filename = "/p/FooTest.java", lnum = 9, col = 0, text = "FooTest.bar: expected 1", type = "E" }, "qf test failure")
eq(items[4].text, "BazTest.q: ", "qf null message")
eq(items[4].filename, nil, "qf null file")
eq(qf.error_count(failures), 3, "error_count")
eq(qf.items(nil), {}, "qf nil")

-- diagnostics grouping
local dg = require("lazygradle.diagnostics").group(items)
eq(dg["/p/A.java"][1], { lnum = 2, col = 4, message = "oops", severity = 1, source = "lazygradle" }, "diag error")
eq(dg["/p/B.kt"][1].severity, 2, "diag warn")
eq(dg["/p/B.kt"][1].col, 0, "diag col clamp")
eq(dg[NIL], nil, "diag skips fileless")

-- statusline
local sl = require("lazygradle.statusline")
eq(sl.text({ phase = "idle" }), "gradle: idle", "sl idle")
eq(sl.text({ phase = "running", task = "build" }), "gradle: running build", "sl running")
eq(sl.text({ phase = "done", status = "success" }), "gradle: ok", "sl ok")
eq(sl.text({ phase = "done", status = "failed", errors = 3 }), "gradle: 3 failed", "sl failed n")
eq(sl.text({ phase = "done", status = "failed", errors = 0 }), "gradle: failed", "sl failed")
eq(sl.text({ phase = "done", status = "cancelled" }), "gradle: cancelled", "sl cancelled")

-- tasks
local tasks = require("lazygradle.tasks")
eq(tasks.filter({ "build", "bootRun", "test" }, "b"), { "build", "bootRun" }, "complete filter")
local pi = tasks.build_items(
  { { id = "s1", label = "fast", task_name = "build" } },
  { { task = "test" }, { task = "test" }, { task = "build" } },
  { { name = "build", description = "Assembles" }, { name = "clean", description = NIL } })
eq(#pi, 5, "picker count")
eq(pi[1].saved, "s1", "picker saved first")
eq(pi[2].kind, "recent", "picker recent")
eq(pi[4].label, "build  Assembles", "picker desc")
eq(pi[5].label, "clean", "picker nil desc")

-- float geometry
local fl = require("lazygradle.float")
eq(fl.geometry({ width = 0.5, height = 0.5 }, 100, 52), { width = 50, height = 25, col = 25, row = 12 }, "geometry")

-- root.buf_path: special buffers have no file
eq(root.buf_path("/p/A.java", ""), "/p/A.java", "buf_path file")
eq(root.buf_path("", ""), nil, "buf_path unnamed")
eq(root.buf_path("/p/x", "quickfix"), nil, "buf_path quickfix")
eq(root.buf_path("term:///tmp//110442:echo hi", "terminal"), nil, "buf_path terminal")
eq(root.buf_path("fugitive:///p/.git//abc", ""), nil, "buf_path scheme")

-- init.pick_edit_window: never a float
local lg = require("lazygradle")
local floats = { [1001] = true }
local function is_float(w) return floats[w] == true end
eq(lg.pick_edit_window({ 1000, 1001, 1002 }, is_float, 1001, 1002), 1002, "edit win: previous when current is the float")
eq(lg.pick_edit_window({ 1000, 1001 }, is_float, 1001, nil), 1000, "edit win: first normal window")
eq(lg.pick_edit_window({ 1000, 1002 }, is_float, 1002, 1000), 1002, "edit win: current normal window")
eq(lg.pick_edit_window({ 1001 }, is_float, 1001, nil), nil, "edit win: none")
eq(type(lg.open_location), "function", "open_location exported")

-- tasks.load: callers during a load are queued; failures release them
local pending_cb, pending_fail
cli.query = function(_, _, cb, on_fail) pending_cb, pending_fail = cb, on_fail return {} end
local got = {}
tasks.load("/r1")
tasks.load("/r1", function(c) got[#got + 1] = c and #c.names or "nil" end)
tasks.load("/r1", function(c) got[#got + 1] = c and #c.names or "nil" end)
pending_cb({ tasks = { { name = "build" }, { name = "test" } } })
eq(got, { 2, 2 }, "tasks.load queued callbacks fire")
got = {}
tasks.load("/r2", function(c) got[#got + 1] = c and #c.names or "nil" end)
pending_fail()
eq(got, { "nil" }, "tasks.load failure releases waiters")
got = {}
tasks.load("/r2", function(c) got[#got + 1] = c and #c.names or "nil" end)
pending_cb({ tasks = { { name = "x" } } })
eq(got, { 1 }, "tasks.load retries after a failure")

print(("%d checks, %d failed"):format(total, fails))
os.exit(fails == 0 and 0 or 1)
