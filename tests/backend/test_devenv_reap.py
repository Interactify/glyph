"""The pure half of the reap: argv shapes and the rules for reading a process table.

No tmux, no `ps`, no `lsof` — the same discipline `test_devenv_tmux.py` keeps, so these assert the
decisions rather than the machine. `test_devenv_runner.py` drives a REAL process tree through a
start/stop cycle, which is what proves the decisions are the right ones."""
from glyph.devenv import reap


def test_panes_are_asked_for_by_session_so_a_dotted_window_name_needs_no_resolving():
    """The `session:window.pane` grammar splits on the FIRST dot, which is why every other reader
    in devenv has to resolve a window id first (`runner.window_target`). This asks about the
    session, so a window called `acme.example/dev` is just text in a column."""
    argv = reap.list_panes_argv("glyph-p1")
    assert argv[:4] == ["tmux", "list-panes", "-s", "-t"]
    assert argv[4] == "glyph-p1"
    assert reap.parse_panes("acme.example/dev\t4321\n") == {"acme.example/dev": 4321}


def test_a_pane_line_without_a_pid_is_dropped_not_guessed_at():
    assert reap.parse_panes("dev\tnot-a-pid\nweb\t99\n") == {"web": 99}
    assert reap.parse_panes("") == {}


def test_the_first_pane_of_a_window_wins():
    """Glyph never splits a window, so a second pane is something a person opened; the pane holding
    the service is the one tmux made first."""
    assert reap.parse_panes("dev\t100\ndev\t200\n") == {"dev": 100}


def test_a_ps_row_that_is_not_three_integers_is_skipped():
    """Never defaulted: a zero in any column would make a pid look like init's child, or like the
    leader of a group of its own — either one selects the wrong processes."""
    assert reap.parse_ps("1 0 1\nbroken\n7 1\n9 1 9\n") == [(1, 0, 1), (9, 1, 9)]


def test_a_descendant_that_left_the_pane_group_is_still_reaped():
    """The whole reason this module exists. tmux SIGHUPs the pane's process group, so a child that
    called setsid survives it — measured against tmux 3.7c. It is still a descendant, so the ppid
    walk finds it."""
    rows = [(100, 1, 100),        # the pane
            (101, 100, 100),      # npm, in the pane's group
            (102, 101, 102)]      # the server, in a group of its OWN — what tmux cannot reach
    assert reap.reapable(rows, [100]) == {100, 101, 102}


def test_a_group_member_whose_parent_already_exited_is_still_reaped():
    """The other half, and neither relation implies the other: once the npm wrapper exits, the
    server it started has no ppid link back to the pane, but it is still sitting in the pane's
    group."""
    rows = [(100, 1, 100), (102, 1, 100)]
    assert reap.reapable(rows, [100]) == {100, 102}


def test_a_group_a_descendant_started_is_not_swept_with_it():
    """tmux vouches for the PANE's group and for nothing else. A descendant that leads a group of
    its own may be sharing it with anything, so only that descendant is taken, not its group."""
    rows = [(100, 1, 100),
            (101, 100, 100),
            (102, 101, 102),      # a descendant leading its own group
            (103, 1, 102)]        # a stranger in that group — NOT a descendant of the pane
    assert reap.reapable(rows, [100]) == {100, 101, 102}


def test_init_is_never_a_root():
    """A pgid of 0 or a root of 1 read out of a mangled listing would select most of the machine."""
    rows = [(1, 0, 1), (2, 1, 2), (3, 1, 3)]
    assert reap.reapable(rows, [1]) == set()
    assert reap.reapable(rows, [0]) == set()


def test_a_protected_pid_is_never_returned_even_as_a_root():
    rows = [(100, 1, 100), (101, 100, 100)]
    assert reap.reapable(rows, [100], protect={100}) == set()
    assert reap.reapable(rows, [100], protect={101}) == {100}


def test_glyph_running_inside_the_pane_is_protected_by_its_whole_ancestry():
    """The failure this guards is Glyph vanishing when the user presses Stop. A server started from
    a terminal is a DESCENDANT of that pane, and the process actually in the group is an ancestor
    several links up — protecting `os.getpid()` alone would not have caught it."""
    rows = [(100, 1, 100),        # the pane
            (101, 100, 100),      # a shell under it
            (102, 101, 100),      # Glyph's launcher
            (103, 102, 100)]      # Glyph itself
    # init rides along at the top of every ancestry, which costs nothing: `reapable` already
    # refuses a root of 1 and never returns a pid that low.
    assert reap.ancestors(rows, 103) == {103, 102, 101, 100, 1}
    assert reap.reapable(rows, [100], protect=reap.ancestors(rows, 103)) == set()


def test_ancestors_of_a_pid_the_listing_does_not_know_is_just_that_pid():
    assert reap.ancestors([(1, 0, 1)], 999) == {999}


def test_alive_is_what_the_table_still_shows():
    rows = [(100, 1, 100), (102, 1, 102)]
    assert reap.alive(rows, {100, 101, 102}) == {100, 102}
    assert reap.alive([], {100}) == set()


def test_kill_names_its_signal_and_goes_lowest_pid_first():
    """A signal NUMBER is one transposition away from a different signal. Lowest first so a parent
    is signalled before children it might otherwise restart."""
    assert reap.kill_argv({30, 10, 20, 10}, "TERM") == ["kill", "-TERM", "10", "20", "30"]
    assert reap.kill_argv([7], "KILL") == ["kill", "-KILL", "7"]


def test_listening_asks_the_same_way_portguard_does():
    """A machine where one works is a machine where the other does."""
    assert reap.listening_argv(5173) == ["lsof", "-nP", "-iTCP:5173", "-sTCP:LISTEN", "-t"]
    assert reap.parse_listening("4321\n4322\n") == {4321, 4322}
    assert reap.parse_listening("") == set()
