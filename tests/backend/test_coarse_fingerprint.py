# tests/backend/test_coarse_fingerprint.py
from glyph.agent.loop import coarse_fingerprint
import json


def test_varied_pytest_commands_collapse():
    a = coarse_fingerprint("shell", json.dumps({"command": "cd /a && python -m pytest tests/ -v 2>&1"}))
    b = coarse_fingerprint("shell", json.dumps({"command": "cd /b && python -m pytest tests/test_x.py"}))
    assert a == b                                   # same coarse action despite different paths/flags


def test_inline_python_snippets_collapse():
    a = coarse_fingerprint("shell", json.dumps({"command": 'python3 -c "from playwright.sync_api import x"'}))
    b = coarse_fingerprint("shell", json.dumps({"command": 'python3 -c "import other; other.run()"'}))
    assert a == b                                   # quoted body stripped → same bucket


def test_different_programs_differ():
    a = coarse_fingerprint("shell", json.dumps({"command": "python -m pytest tests/"}))
    b = coarse_fingerprint("shell", json.dumps({"command": "python run_crawler.py"}))
    assert a != b


def test_files_fingerprint_is_action_and_path():
    fp = coarse_fingerprint("files", json.dumps({"action": "edit", "path": "src/x.py"}))
    assert fp == "files:edit:src/x.py"


def test_gateway_mcp_calls_to_different_tools_do_not_share_a_bucket():
    """Every MCP tool a run uses arrives as `mcp_call`, so a bare tool-name fingerprint put reads,
    writes and every server in one failure bucket. Observed 2026-09-05: seven failures across seven
    different Fennara tools halted a run that was making real progress, reported as stuck
    repeating 'mcp_call'."""
    write = coarse_fingerprint("mcp_call", json.dumps(
        {"server": "fennara:0ab08bd7", "tool": "write_or_update_file", "args": {"path": "a.gd"}}))
    read = coarse_fingerprint("mcp_call", json.dumps(
        {"server": "fennara:0ab08bd7", "tool": "get_scene_tree", "args": {}}))
    assert write != read
    assert write == coarse_fingerprint("mcp_call", json.dumps(
        {"server": "fennara:0ab08bd7", "tool": "write_or_update_file", "args": {"path": "b.gd"}}))


def test_the_same_tool_on_two_servers_does_not_share_a_bucket():
    a = coarse_fingerprint("mcp_call", json.dumps({"server": "one", "tool": "search", "args": {}}))
    b = coarse_fingerprint("mcp_call", json.dumps({"server": "two", "tool": "search", "args": {}}))
    assert a != b


def test_a_pinned_mcp_tool_keeps_its_own_name():
    """A pinned tool is registered as `<server>__<tool>`, so it was never collapsed — the gateway
    fix must not disturb it."""
    fp = coarse_fingerprint("fennara_0ab08bd7__validate_scene", json.dumps({"scene": "x.tscn"}))
    assert fp == "fennara_0ab08bd7__validate_scene"


def test_different_remote_commands_over_one_ssh_host_do_not_share_a_bucket():
    """`ssh <host> '<command>'` puts the real action inside the quotes, and the quoted body is
    exactly what the fingerprint strips — so every command ever run on a host collapsed to
    `shell:ssh <host>`. Observed 2026-09-19 on session be8e7f46: 46 distinct commands against
    beta.acme.example shared one counter, and a task that had already installed the nginx site
    and obtained the certificate was halted as 'stuck repeating shell:ssh beta.acme.example'
    while it debugged a php extension. ssh is a transport, not an action."""
    logs = coarse_fingerprint("shell", json.dumps(
        {"command": 'ssh beta.acme.example "docker logs beta-socket 2>&1 | head -30"'}))
    php = coarse_fingerprint("shell", json.dumps(
        {"command": "ssh beta.acme.example 'sudo docker exec beta-php-fpm php -m'"}))
    certbot = coarse_fingerprint("shell", json.dumps(
        {"command": "ssh beta.acme.example 'sudo certbot --nginx -d beta.acme.example'"}))
    assert len({logs, php, certbot}) == 3, (logs, php, certbot)


def test_the_same_remote_command_still_shares_a_bucket():
    """Unwrapping the transport must not stop the detector working: the SAME remote action retried
    with different flags is still one action repeated."""
    a = coarse_fingerprint("shell", json.dumps(
        {"command": "ssh beta.acme.example 'sudo docker exec beta-php-fpm php -m'"}))
    b = coarse_fingerprint("shell", json.dumps(
        {"command": 'ssh -o BatchMode=yes beta.acme.example "sudo docker exec beta-php-fpm php -m | grep pdo"'}))
    assert a == b, (a, b)


def test_the_same_command_on_two_hosts_does_not_share_a_bucket():
    a = coarse_fingerprint("shell", json.dumps({"command": "ssh host-a 'systemctl status nginx'"}))
    b = coarse_fingerprint("shell", json.dumps({"command": "ssh host-b 'systemctl status nginx'"}))
    assert a != b, (a, b)


# ── which program produced the exit status ────────────────────────────────────

from glyph.agent.loop import _exit_status_producer


def test_the_producer_is_the_last_command_of_a_pipeline():
    assert _exit_status_producer("docker logs beta-socket 2>&1 | grep -m2 ECONNREFUSED") == "grep"


def test_the_producer_is_read_through_ssh_and_sh_c():
    cmd = ('ssh beta.acme.example \'sudo docker exec beta-php-fpm '
           'sh -c "ls /usr/lib/php/20190902/ | grep mysql"\'')
    assert _exit_status_producer(cmd) == "grep"


def test_a_pipe_inside_quotes_does_not_split_the_command():
    assert _exit_status_producer("""grep -E "a|b" file.txt""") == "grep"


def test_the_producer_is_the_last_of_a_list():
    assert _exit_status_producer("mkdir -p /tmp/x && test -f /tmp/x/y") == "test"


def test_a_path_qualified_program_is_named_plainly():
    assert _exit_status_producer("/usr/bin/grep -q foo file") == "grep"


def test_different_commands_inside_sh_c_do_not_share_a_bucket():
    """`sh -c '<command>'` is the same shape as `ssh <host> '<command>'` — a place to run something,
    with the real action inside the quotes. Replaying session be8e7f46 through the ssh fix showed
    five distinct commands still collapsed into one `sh -c` bucket."""
    dpkg = coarse_fingerprint("shell", json.dumps(
        {"command": 'ssh host \'sudo docker exec app sh -c "dpkg -l | grep php7.4-mysql"\''}))
    ls = coarse_fingerprint("shell", json.dumps(
        {"command": 'ssh host \'sudo docker exec app sh -c "ls /usr/local/etc/php/conf.d/"\''}))
    assert dpkg != ls, (dpkg, ls)


def test_an_interpreter_snippet_still_collapses():
    """Peeling `sh -c` must not peel `python3 -c`: two inline snippets ARE one action retried."""
    a = coarse_fingerprint("shell", json.dumps({"command": 'python3 -c "import a; a.run()"'}))
    b = coarse_fingerprint("shell", json.dumps({"command": 'python3 -c "import b; b.run()"'}))
    assert a == b, (a, b)


def test_an_escaped_quote_does_not_leak_argument_text_into_the_bucket():
    """The quoted-body strip stopped at the first `\\"` inside a double-quoted argument, so the rest
    of the argument became fingerprint tokens and two retries of one command read as two actions."""
    a = coarse_fingerprint("shell", json.dumps(
        {"command": 'php -r "var_dump(function_exists(\\"mysqlnd_allocator\\"));"'}))
    b = coarse_fingerprint("shell", json.dumps(
        {"command": 'php -r "var_dump(function_exists(\\"pdo_mysql\\"));"'}))
    assert a == b == "shell:php -r", (a, b)


def test_a_wrapper_body_followed_by_more_commands_still_names_the_first_action():
    """`sh -c "A"; B` is not one quoted argument. Peeling the wrapper before splitting the list
    left the opening quote behind, the quoted-body strip then ate `"A"`, and the fingerprint came
    out EMPTY — every such command in a run shared one nameless bucket (seq 243 of session
    be8e7f46)."""
    cmd = ("ssh host 'sudo docker exec app sh -c \"dpkg -l | grep php7.4-mysql; "
           "apt-cache policy php7.4-mysql 2>/dev/null | head -4\"; "
           "sudo docker exec app sh -c \"php -i 2>/dev/null | grep -A2 pdo_mysql | head -6\"; "
           "sudo tail -5 /var/log/laravel.log 2>/dev/null'")
    fp = coarse_fingerprint("shell", json.dumps({"command": cmd}))
    assert fp == "shell:host dpkg -l", fp


def test_a_leading_cd_is_still_dropped_before_the_list_is_split():
    """`cd /a && <command>` must keep naming the command, not the cd."""
    a = coarse_fingerprint("shell", json.dumps({"command": "cd /a && python -m pytest tests/ -v 2>&1"}))
    assert a == "shell:python -m pytest", a
