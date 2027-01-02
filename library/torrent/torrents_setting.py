from library import usage
from library.torrent import torrents_start
from library.utils import arggroups, argparse_utils, objects, printing, processes, strings

_UNSET = object()

CLEARABLE_PREFERENCES = frozenset({
    "add_trackers",
    "add_trackers_url",
    "announce_ip",
    "autorun_on_torrent_added_program",
    "autorun_program",
    "banned_IPs",
    "bypass_auth_subnet_whitelist",
    "current_interface_address",
    "current_network_interface",
    "dyndns_domain",
    "dyndns_password",
    "dyndns_username",
    "i2p_address",
    "ip_filter_path",
    "mail_notification_email",
    "mail_notification_password",
    "mail_notification_sender",
    "mail_notification_smtp",
    "mail_notification_username",
    "proxy_ip",
    "proxy_password",
    "proxy_username",
    "web_ui_custom_http_headers",
    "web_ui_https_cert_path",
    "web_ui_https_key_path",
    "web_ui_reverse_proxies_list",
})


def parse_args():
    parser = argparse_utils.ArgumentParser(usage=usage.torrents_setting)
    arggroups.qBittorrent(parser)
    arggroups.debug(parser)

    parser.add_argument("key")
    parser.add_argument("value", nargs="?", type=strings.load_string, default=_UNSET)
    parser.add_argument("--clear", action="store_true", help="Clear a preference that supports an empty value")
    args = parser.parse_args()
    value_provided = args.value is not _UNSET
    if not value_provided:
        args.value = None
    if isinstance(args.value, str) and not args.value:
        parser.error("empty VALUE is not allowed; omit VALUE to display or use --clear")
    if args.clear and value_provided:
        parser.error("--clear cannot be combined with VALUE")
    args.value_provided = value_provided
    arggroups.args_post(args, parser)
    return args


def torrents_setting() -> None:
    args = parse_args()
    value_provided = getattr(args, "value_provided", args.value is not None)

    qbt_client = torrents_start.start_qBittorrent(args)
    preferences = qbt_client.app_preferences()

    existing = {k: v for k, v in preferences.items() if args.key == k}
    if len(existing) == 0:
        existing = {k: v for k, v in preferences.items() if args.key in k}
    if len(existing) == 0:
        processes.exit_error(f"No matches for {args.key} in {preferences.keys()}")

    if (args.clear or value_provided) and len(existing.keys()) > 1:
        selected_keys = processes.fzf_select(existing.keys(), multi=False)
        existing = {k: v for k, v in existing.items() if k in selected_keys}
        args.key = selected_keys[0]

    printing.extended_view(existing)
    print()

    if args.clear and args.key not in CLEARABLE_PREFERENCES:
        processes.exit_error(f"{args.key} does not support --clear")
    if not args.clear and not value_provided:
        return

    if args.key not in existing:
        processes.exit_error(f"{args.key} not in {existing.keys()}")

    new_pref = {args.key: "" if args.clear else args.value}
    printing.extended_view(new_pref)

    qbt_client.app_set_preferences(new_pref)
    print()

    preferences = qbt_client.app_preferences()
    existing = objects.dict_filter_similar_key(preferences, args.key)
    printing.extended_view(existing)
