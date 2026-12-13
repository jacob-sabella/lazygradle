import sys


def main() -> int:
    """Console entry point: TUI without a subcommand, headless CLI otherwise.

    Textual is imported lazily (only when the TUI launches) so headless
    subcommands start fast and work without a TTY. Logging is configured by
    cli.main.main().
    """
    from cli.main import main as cli_main

    return cli_main()


if __name__ == "__main__":
    sys.exit(main())
