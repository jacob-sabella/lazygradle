-- Minimal Neovim config for the e2e scenarios: this checkout's plugin and nothing else.
-- LAZYGRADLE_REPO and LAZYGRADLE_EXE are set by the harness.
vim.opt.runtimepath:prepend(vim.env.LAZYGRADLE_REPO)
vim.o.swapfile = false
vim.o.shadafile = "NONE"
vim.o.number = true
vim.o.signcolumn = "yes"
vim.o.termguicolors = true
vim.o.showmode = false
vim.o.laststatus = 3
vim.o.more = false
vim.o.shortmess = vim.o.shortmess .. "I"
vim.o.statusline = " %f %m%=%{v:lua.require'lazygradle'.statusline()}  %l:%c "
pcall(vim.cmd.colorscheme, "habamax")
vim.diagnostic.config({ virtual_text = true, signs = true })
require("lazygradle").setup({ executable = vim.env.LAZYGRADLE_EXE, keymap = "<leader>gg" })
vim.cmd("runtime plugin/lazygradle.lua")
