"""Interactive shell: python -m minidb shop.db"""
import sys

from . import Database, SQLError


def format_table(result):
    cells = [result.columns] + [["NULL" if v is None else str(v) for v in row] for row in result.rows]
    widths = [max(len(r[i]) for r in cells) for i in range(len(result.columns))]
    lines = [" | ".join(v.ljust(w) for v, w in zip(row, widths)).rstrip() for row in cells]
    lines.insert(1, "-+-".join("-" * w for w in widths))
    return "\n".join(lines)


def main():
    db = Database(sys.argv[1] if len(sys.argv) > 1 else "mini.db")
    interactive = sys.stdin.isatty()
    buffer = ""
    try:
        while True:
            line = input(("...> " if buffer else "minidb> ") if interactive else "")
            buffer += line + "\n"
            if not line.rstrip().endswith(";"):
                if line.strip() in (".exit", ".quit"):
                    break
                continue
            sql, buffer = buffer, ""
            try:
                result = db.execute(sql)
                if result.columns:
                    print(format_table(result))
                elif result.count:
                    print(f"{result.count} row(s)")
            except (SQLError, ValueError, RecursionError) as error:
                print(f"error: {error}")
    except (EOFError, KeyboardInterrupt):
        pass
    finally:
        db.close()


if __name__ == "__main__":
    main()
