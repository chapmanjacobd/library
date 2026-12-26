import argparse, contextlib, json, shlex, sys

from library.utils import config, nums
from library.utils.consts import SQLITE_EXTENSIONS
from library.utils.iterables import flatten
from library.utils.strings import format_two_columns, load_string

STDIN_DASH = ["-"]
MAX_SLICE_PARTS = 3
MIN_SLICE_PARTS = 2


def read_stdin(prog=None):
    prog = prog or sys.argv[0]
    print(f"{prog}: Reading from stdin...", file=sys.stderr)
    # Blank lines must not become "" paths: downstream tools resolve "" to the
    # current directory, which turns a blank help line into "move everything here".
    paths = [s.strip() for s in sys.stdin.readlines() if s.strip()]
    return paths or None


def open_text_input(parser: argparse.ArgumentParser, path: str):
    # argparse.FileType is deprecated; open the path (or use stdin) after parsing instead
    if path == "-":
        return sys.stdin
    try:
        return open(path, encoding="utf-8")
    except OSError as error:
        parser.error(f"can't open '{path}': {error}")


class ArgparseList(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):  # ruff: ignore[unused-method-argument]
        items = getattr(namespace, self.dest, None) or []

        if isinstance(values, str):
            items.extend(values.split(","))  # type: ignore
        else:
            items.extend(flatten(s.split(",") for s in values))  # type: ignore

        setattr(namespace, self.dest, items)


class ArgparseSlice(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):  # ruff: ignore[unused-method-argument]
        if not isinstance(values, str):
            raise TypeError

        if ":" in values:
            parts = values.split(":")
            if len(parts) > MAX_SLICE_PARTS:
                raise ValueError

            start = ""
            stop = ""
            step = ""
            if len(parts) >= 1:
                start = parts[0]
            if len(parts) >= MIN_SLICE_PARTS:
                stop = parts[1]
            if len(parts) == MAX_SLICE_PARTS:
                step = parts[2]

            slice_obj = slice(int(start) if start else None, int(stop) if stop else None, int(step) if step else None)
        else:
            slice_obj = slice(int(values), None)

        setattr(namespace, self.dest, slice_obj)


class ArgparseDict(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):  # ruff: ignore[unused-method-argument]
        try:
            d = {}
            k_eq_v = list(values.split(" "))
            for s in k_eq_v:
                k, v = s.split("=", 1)
                v_strip = v.strip()
                if any(sym in v for sym in (" [", " {")):
                    d[k] = load_string(v)
                elif v_strip in ("True", "False"):
                    d[k] = v_strip == "True"
                elif v_strip.isnumeric():
                    d[k] = nums.safe_int_float_str(v_strip)
                else:
                    d[k] = v

        except ValueError as ex:
            msg = f'Could not parse argument "{values}" as k1=1 k2=2 format {ex}'
            raise argparse.ArgumentError(self, msg) from ex
        setattr(namespace, self.dest, d)


class ArgparseArgsOrStdin(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):  # ruff: ignore[unused-method-argument]
        if values == STDIN_DASH:
            lines = read_stdin(parser.prog)
        else:
            lines = values
        setattr(namespace, self.dest, lines)


class ArgparseArgsOrStdinGen(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):  # ruff: ignore[unused-method-argument]
        if values == STDIN_DASH:
            print(f"{parser.prog}: Reading from stdin...", file=sys.stderr)
            lines = sys.stdin
        else:
            lines = values
        setattr(namespace, self.dest, lines)


def is_sqlite(path):
    if path == ":memory:":
        return True
    if not path.lower().endswith(SQLITE_EXTENSIONS):
        return False

    try:
        with open(path, "rb") as f:
            header = f.read(16)
        return header == b"SQLite format 3\000"
    except OSError:
        return False


def type_to_str(t):
    type_dict = {
        int: "Integer",
        float: "Float",
        bool: "Boolean",
        str: "String",
        list: "List",
        tuple: "Tuple",
        dict: "Dictionary",
        set: "Set",
    }
    _type = type_dict.get(t)

    if _type is None and getattr(t, "__annotations__", False):
        _type = type_dict.get(t.__annotations__["return"])
    if _type is None:
        _type = "Value"

    return _type.upper()


def default_to_str(obj):
    if obj is None:
        return None
    elif isinstance(obj, (list, tuple, set)):
        if len(obj) == 0:
            return None
        else:
            return '"' + ", ".join(shlex.quote(s) for s in obj) + '"'
    elif isinstance(obj, dict):
        return json.dumps(obj)
    if isinstance(obj, str):
        return '"' + str(obj) + '"'
    else:
        return str(obj)


class CustomHelpFormatter(argparse.RawTextHelpFormatter):
    def _metavar_formatter(self, action, default_metavar):
        if action.metavar is not None:
            result = action.metavar
        elif action.choices is not None:
            choice_strs = [str(choice) for choice in action.choices]
            result = "{%s}" % " ".join(choice_strs)
        else:
            result = default_metavar

        def format(tuple_size):  # ruff: ignore[builtin-variable-shadowing]
            if isinstance(result, tuple):
                return result
            else:
                return (result,) * tuple_size

        return format

    def _format_args(self, action, default_metavar):
        get_metavar = self._metavar_formatter(action, default_metavar)
        if action.nargs == argparse.ZERO_OR_MORE:
            result = "[%s ...]" % get_metavar(1)
        elif action.nargs == argparse.ONE_OR_MORE:
            result = "%s ..." % get_metavar(1)
        else:
            result = super()._format_args(action, default_metavar)
        return result

    def _format_default(self, action, opts):
        default = ""
        if action.default is not None:
            if isinstance(action, argparse.BooleanOptionalAction):
                if action.default:
                    default = opts[0]
                else:
                    default = opts[1]
            elif isinstance(action, (argparse._StoreTrueAction, argparse._StoreFalseAction)):  # ruff: ignore[private-member-access]
                pass
            elif action.default == "":
                pass
            else:
                default = default_to_str(action.default)
        return default

    def _format_usage(self, usage, actions, groups, prefix):
        if usage is None:
            return super()._format_usage(usage, actions, groups, prefix)

        return "usage: %s\n\n" % usage

    def _format_action(self, action):
        if action.help is argparse.SUPPRESS:
            return ""
        help_text = self._expand_help(action) if action.help else ""

        if help_text == "show this help message and exit":
            return ""  # not very useful self-referential humor

        subactions = [self._format_action(subaction) for subaction in self._iter_indented_subactions(action)]

        opts = action.option_strings
        if not opts and not help_text:
            return ""
        elif not opts:  # positional with help text
            opts = [action.dest.upper()]

        if len(opts) == 1:
            left = opts[0]
        elif isinstance(action, argparse.BooleanOptionalAction):
            left = f"{opts[0]} / {opts[1]}"
        elif opts[-1].startswith("--"):
            left = opts[0]
        else:
            left = f"{opts[0]} ({opts[-1]})"

        left += "\n  " + self._format_args(action, type_to_str(action.type or str))
        left += "\n"

        default = self._format_default(action, opts)
        const = default_to_str(action.const)

        extra = []
        if default:
            extra.append(f"default: {default}")
        if not isinstance(action, (argparse._StoreTrueAction, argparse._StoreFalseAction)) and const:  # ruff: ignore[private-member-access]
            extra.append(f"const: {const}")
        extra = "; ".join(extra)

        extra = extra.rstrip()
        if extra:
            help_text = help_text or ""
            if help_text:
                help_text += " "
            help_text += f"({extra})"

        return "".join(subactions) + format_two_columns(left, help_text)


def has_database_flag(argv):
    return any(arg in {"--db", "-db"} or arg.startswith(("--db=", "-db=")) for arg in argv)


class ArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        usage = kwargs.get("usage")
        canonical_prog = sys.argv[0] if sys.argv and sys.argv[0].startswith("library ") else None
        if usage and canonical_prog:
            from library import __main__ as cli

            # Rewrite the usage string's own examples/header to the canonical v4 path
            # (`canonicalize_usage_for_command` never mutates argv).
            usage = cli.canonicalize_usage_for_command(
                usage,
                canonical_prog.removeprefix("library "),
            )
            kwargs["usage"] = usage

        kwargs["prog"] = canonical_prog or " ".join((usage or "").split(" ", maxsplit=3)[0:2]).strip() or None
        kwargs["formatter_class"] = lambda prog: CustomHelpFormatter(prog, max_help_position=40)
        super().__init__(*args, **kwargs)

    def _without_database_positional(self, args):
        argv = list(sys.argv[1:] if args is None else args)
        if not has_database_flag(argv):
            return contextlib.nullcontext()

        database_actions = [
            action
            for action in self._actions  # ruff: ignore[private-member-access]
            if getattr(action, "database_positional", False)
        ]
        if not database_actions:
            return contextlib.nullcontext()

        positions = [
            (self._actions.index(action), action)  # ruff: ignore[private-member-access]
            for action in database_actions
        ]

        @contextlib.contextmanager
        def temporarily_removed():
            for action in database_actions:
                self._actions.remove(action)  # ruff: ignore[private-member-access]
            try:
                yield
            finally:
                for position, action in sorted(positions):
                    self._actions.insert(position, action)  # ruff: ignore[private-member-access]

        return temporarily_removed()

    def parse_known_args(self, args=None, namespace=None):
        prepared_args = config.prepare_parser_argv(self, args)
        with self._without_database_positional(prepared_args):
            return super().parse_known_args(prepared_args, namespace)

    def parse_known_intermixed_args(self, args=None, namespace=None):
        prepared_args = config.prepare_parser_argv(self, args)
        with self._without_database_positional(prepared_args):
            return super().parse_known_intermixed_args(prepared_args, namespace)


def arggroup_parser(functions):
    temp_parser = ArgumentParser(add_help=False)
    for func in functions:
        func(temp_parser)
    return {a.dest: a for a in temp_parser._actions}  # ruff: ignore[private-member-access]


def forward_arggroups(args, *arggroups, **overrides):
    forward_args = []
    actions = arggroup_parser(arggroups)
    destinations = set(actions.keys())

    for key in destinations:
        argv = getattr(args, key, None)

        if key in overrides:
            forward_args.append(f"--{key.replace('_', '-')}")
            forward_args.append(str(overrides[key]))
        elif argv is None:
            pass  # nothing to send...
        elif isinstance(argv, bool):
            if isinstance(actions[key], argparse.BooleanOptionalAction):
                if argv:
                    forward_args.append(f"--{key.replace('_', '-')}")
                else:
                    forward_args.append(f"--no-{key.replace('_', '-')}")
            elif argv:
                forward_args.append(f"--{key.replace('_', '-')}")
                # flags have no values
        else:
            forward_args.append(f"--{key.replace('_', '-')}")
            forward_args.append(str(argv))

    for key in overrides.keys():
        if key not in destinations:
            msg = f"Override {key} not found in provided arggroups"
            raise ValueError(msg)

    return forward_args
