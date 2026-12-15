from glyph.improve.extract_schema import extract
from tests.backend.multirepo_fixture import build_multirepo


def test_laravel_migration_columns_are_producers(tmp_path):
    parts = build_multirepo(tmp_path)
    sites = extract("backend", parts["backend"])
    produced = {s.canonical for s in sites if s.role == "produces"}
    assert {"jobs.status", "jobs.percent", "jobs.output_url"} <= produced
    assert all(s.kind == "table" and s.method == "" for s in sites)


def test_node_query_builder_writes_are_consumers(tmp_path):
    parts = build_multirepo(tmp_path)
    sites = extract("relay", parts["relay"])
    consumed = {s.canonical for s in sites if s.role == "consumes"}
    assert {"jobs.status", "jobs.percent", "jobs.output_url"} <= consumed
    site = next(s for s in sites if s.canonical == "jobs.status")
    assert site.file == "index.js" and site.line > 0


def test_a_renamed_column_shows_up_as_a_different_producer(tmp_path):
    root = tmp_path / "be"
    (root / "database" / "migrations").mkdir(parents=True)
    (root / "database" / "migrations" / "2024_02_02_000000_rename.php").write_text(
        "<?php\n"
        "Schema::table('jobs', function (Blueprint $table) {\n"
        "    $table->renameColumn('status', 'state');\n"
        "});\n", encoding="utf-8")
    produced = {s.canonical for s in extract("backend", root)}
    assert "jobs.state" in produced
    assert "jobs.status" not in produced


def test_a_migration_class_with_a_down_method_does_not_reverse_the_rename(tmp_path):
    """The reviewer's finding 1: a standard Laravel migration renames in up() and reverses the same
    rename in down(). Laravel's own stub generator emits this exact shape, so replaying the file with
    no awareness of function boundaries makes the extractor report the pre-rename column — one that
    no longer exists — as if the rename never happened."""
    root = tmp_path / "be"
    (root / "database" / "migrations").mkdir(parents=True)
    (root / "database" / "migrations" / "2024_02_02_000000_rename_status_on_jobs_table.php").write_text(
        "<?php\n"
        "\n"
        "use Illuminate\\Database\\Migrations\\Migration;\n"
        "use Illuminate\\Database\\Schema\\Blueprint;\n"
        "use Illuminate\\Support\\Facades\\Schema;\n"
        "\n"
        "class RenameStatusOnJobsTable extends Migration\n"
        "{\n"
        "    public function up()\n"
        "    {\n"
        "        Schema::table('jobs', function (Blueprint $table) {\n"
        "            $table->renameColumn('status', 'state');\n"
        "        });\n"
        "    }\n"
        "\n"
        "    public function down()\n"
        "    {\n"
        "        Schema::table('jobs', function (Blueprint $table) {\n"
        "            $table->renameColumn('state', 'status');\n"
        "        });\n"
        "    }\n"
        "}\n", encoding="utf-8")
    produced = {s.canonical for s in extract("backend", root)}
    assert "jobs.state" in produced
    assert "jobs.status" not in produced


def test_fillable_columns_on_an_eloquent_model_are_producers(tmp_path):
    """Finding 2: $fillable is a named producer source in the module's own docstring, but nothing
    implemented it. The table is derived from the class name by Laravel's convention when there is no
    explicit $table property."""
    root = tmp_path / "be"
    (root / "app" / "Models").mkdir(parents=True)
    (root / "app" / "Models" / "Job.php").write_text(
        "<?php\n"
        "\n"
        "class Job extends Model\n"
        "{\n"
        "    protected $fillable = ['status', 'percent'];\n"
        "}\n", encoding="utf-8")
    sites = extract("backend", root)
    produced = {s.canonical for s in sites if s.role == "produces"}
    assert {"jobs.status", "jobs.percent"} <= produced
    assert all(s.kind == "table" and s.method == "" for s in sites)


def test_fillable_uses_the_explicit_table_property_when_present(tmp_path):
    root = tmp_path / "be"
    (root / "app" / "Models").mkdir(parents=True)
    (root / "app" / "Models" / "Job.php").write_text(
        "<?php\n"
        "class Job extends Model\n"
        "{\n"
        "    protected $table = 'render_jobs';\n"
        "    protected $fillable = ['status'];\n"
        "}\n", encoding="utf-8")
    produced = {s.canonical for s in extract("backend", root) if s.role == "produces"}
    assert "render_jobs.status" in produced
    assert "jobs.status" not in produced


def test_raw_sql_writes_in_the_relay_are_consumers(tmp_path):
    """Finding 2: raw-SQL writes are the other half of the promised-but-missing contract. Both the
    INSERT column list and the UPDATE assignment list must yield table.column consumer sites."""
    root = tmp_path / "relay"
    root.mkdir(parents=True)
    (root / "index.js").write_text(
        "function save(status, percent) {\n"
        "  db.query('INSERT INTO jobs (status, percent) VALUES (?, ?)', [status, percent]);\n"
        "  db.query('UPDATE jobs SET status = ?, percent = ? WHERE id = ?', [status, percent, id]);\n"
        "}\n", encoding="utf-8")
    sites = extract("relay", root)
    consumed = {s.canonical for s in sites if s.role == "consumes"}
    assert {"jobs.status", "jobs.percent"} <= consumed
    assert all(s.kind == "table" and s.method == "" and not s.parsed for s in sites)


def test_a_comma_inside_a_quoted_value_does_not_fabricate_a_column(tmp_path):
    """Finding 3, demonstrated by the reviewer: .update({ status: 'a,b' }) used to yield jobs.b — a
    column invented from inside a quoted string, because the body was split naively on every comma."""
    root = tmp_path / "relay"
    root.mkdir(parents=True)
    (root / "index.js").write_text(
        "const knex = require('knex')(config)\n"
        "async function weird(id) {\n"
        "  await knex('jobs').update({ status: 'a,b' })\n"
        "}\n", encoding="utf-8")
    consumed = {s.canonical for s in extract("relay", root)}
    assert consumed == {"jobs.status"}


def test_a_nested_object_does_not_truncate_the_capture_or_fabricate_columns(tmp_path):
    """Finding 3: the old [^}]* capture stopped at the first '}', which is the nested object's closing
    brace, then split what was left on every comma — inventing columns from inside the nested value."""
    root = tmp_path / "relay"
    root.mkdir(parents=True)
    (root / "index.js").write_text(
        "const knex = require('knex')(config)\n"
        "async function weird(id) {\n"
        "  await knex('jobs').update({ status: 'running', meta: { a: 1, b: 2 } })\n"
        "}\n", encoding="utf-8")
    consumed = {s.canonical for s in extract("relay", root)}
    assert "jobs.status" in consumed
    assert "jobs.a" not in consumed
    assert "jobs.b" not in consumed


def test_es6_shorthand_property_still_works(tmp_path):
    """Guard against a regression in the brace/quote-aware rewrite of the mutation-body scanner."""
    root = tmp_path / "relay"
    root.mkdir(parents=True)
    (root / "index.js").write_text(
        "const knex = require('knex')(config)\n"
        "async function progress(id, percent) {\n"
        "  await knex('jobs').update({ status: 'running', percent })\n"
        "}\n", encoding="utf-8")
    consumed = {s.canonical for s in extract("relay", root)}
    assert consumed == {"jobs.status", "jobs.percent"}


def test_drop_column_array_form_is_recognised(tmp_path):
    """Finding 4: Laravel's array form of dropColumn was never matched, so a column dropped that way
    kept being reported as a live producer forever."""
    root = tmp_path / "be"
    (root / "database" / "migrations").mkdir(parents=True)
    (root / "database" / "migrations" / "2024_01_01_000000_create_jobs_table.php").write_text(
        "<?php\n"
        "Schema::create('jobs', function (Blueprint $table) {\n"
        "    $table->string('a');\n"
        "    $table->string('b');\n"
        "});\n", encoding="utf-8")
    (root / "database" / "migrations" / "2024_01_02_000000_drop_a_and_b.php").write_text(
        "<?php\n"
        "Schema::table('jobs', function (Blueprint $table) {\n"
        "    $table->dropColumn(['a', 'b']);\n"
        "});\n", encoding="utf-8")
    produced = {s.canonical for s in extract("backend", root)}
    assert "jobs.a" not in produced
    assert "jobs.b" not in produced


def test_migration_scanning_is_scoped_to_database_migrations(tmp_path):
    """Finding 5: a seeder or factory containing a stray Schema:: call must not be interleaved into
    the authoritative filename-ordered migration timeline. Here a seeder's dropColumn would, prior to
    the fix, sort ahead of the migration's create by filename and delete the column from history."""
    root = tmp_path / "be"
    (root / "database" / "migrations").mkdir(parents=True)
    (root / "database" / "migrations" / "2024_01_01_000000_create_jobs_table.php").write_text(
        "<?php\n"
        "Schema::create('jobs', function (Blueprint $table) {\n"
        "    $table->string('status');\n"
        "});\n", encoding="utf-8")
    (root / "database" / "seeders").mkdir(parents=True)
    (root / "database" / "seeders" / "JobSeeder.php").write_text(
        "<?php\n"
        "Schema::table('jobs', function (Blueprint $table) {\n"
        "    $table->dropColumn('status');\n"
        "});\n", encoding="utf-8")
    produced = {s.canonical for s in extract("backend", root)}
    assert "jobs.status" in produced


def test_migration_columns_are_regex_derived_and_say_so(tmp_path):
    """The producer Site omitted the `parsed` argument, so it defaulted to True — claiming a parser
    for a regex over raw PHP. Every end this extractor emits is regex-derived."""
    parts = build_multirepo(tmp_path)
    sites = extract("backend", parts["backend"])
    produced = [s for s in sites if s.role == "produces"]
    assert produced and all(s.parsed is False for s in produced)


def test_spread_and_computed_keys_do_not_invent_columns(tmp_path):
    """`.update({ ...patch, updated_at: now() })` yielded jobs.patch; `.update({ [key]: v })`
    yielded jobs.v; `.insert({ status: 'x', ...rest })` yielded jobs.rest. Each became an
    orphan-consumer edge and an advisory proposal pointing at a column that never existed — a
    fabrication, not an under-report. A spread carries no key name and a computed key's name is
    not in the file at all, so both must yield nothing."""
    root = tmp_path / "relay"
    root.mkdir(parents=True)
    (root / "index.js").write_text(
        "const knex = require('knex')(config)\n"
        "async function save(id, patch, key, v, rest) {\n"
        "  await knex('jobs').update({ ...patch, updated_at: now() })\n"
        "  await knex('jobs').update({ [key]: v })\n"
        "  await knex('jobs').insert({ status: 'x', ...rest })\n"
        "}\n", encoding="utf-8")
    consumed = {s.canonical for s in extract("relay", root) if s.role == "consumes"}
    assert consumed == {"jobs.updated_at", "jobs.status"}


def test_a_brace_inside_a_string_does_not_flip_up_and_down(tmp_path):
    """_active_lines' brace tracker was not quote-aware, unlike the two other scanners in the same
    file. Braces inside a string literal desync the function-name stack: here a default value
    containing `}}` over-pops it back to the outside-any-function frame, so down()'s statements are
    replayed as if they were up()'s — which resurrects the pre-rename column `status` and drops the
    real one, `state`. Under-reporting would be acceptable; pointing consumers at a column that no
    longer exists is the exact fabrication Task 7 fixed."""
    root = tmp_path / "backend"
    mig = root / "database" / "migrations"
    mig.mkdir(parents=True)
    (mig / "2024_01_01_000000_create.php").write_text(
        "<?php\n"
        "class CreateJobs {\n"
        "  public function up() {\n"
        "    Schema::create('jobs', function (Blueprint $table) {\n"
        "      $table->string('status');\n"
        "    });\n"
        "  }\n"
        "}\n", encoding="utf-8")
    (mig / "2024_02_01_000000_rename.php").write_text(
        "<?php\n"
        "class RenameStatus {\n"
        "  public function up() {\n"
        "    Schema::table('jobs', function (Blueprint $table) {\n"
        "      $table->renameColumn('status', 'state');\n"
        "    });\n"
        "  }\n"
        "  public function down() {\n"
        "    Schema::table('jobs', function (Blueprint $table) {\n"
        "      $table->string('template')->default('name }}');\n"
        "      $table->renameColumn('state', 'status');\n"
        "    });\n"
        "  }\n"
        "}\n", encoding="utf-8")
    produced = {s.canonical for s in extract("backend", root) if s.role == "produces"}
    assert "jobs.state" in produced
    assert "jobs.status" not in produced      # down() must not be replayed


def test_an_apostrophe_in_a_line_comment_does_not_flip_up_and_down(tmp_path):
    """_code_braces became quote-aware but not comment-aware: an ordinary English contraction in a
    `//` comment — "Laravel's rename migration" — opened a quote that never closes, freezing the
    brace/function-name tracker so the rest of the file reads as still inside up(). down() then
    gets replayed as if it were up(), resurrecting the pre-rename column: the same fabrication the
    quote-aware fix was meant to close off."""
    root = tmp_path / "backend"
    mig = root / "database" / "migrations"
    mig.mkdir(parents=True)
    (mig / "2024_03_01_000000_rename.php").write_text(
        "<?php\n"
        "\n"
        "// Laravel's rename migration\n"
        "class RenameStatusOnJobsTable extends Migration\n"
        "{\n"
        "    public function up()\n"
        "    {\n"
        "        Schema::table('jobs', function (Blueprint $table) {\n"
        "            $table->renameColumn('status', 'state');\n"
        "        });\n"
        "    }\n"
        "\n"
        "    public function down()\n"
        "    {\n"
        "        Schema::table('jobs', function (Blueprint $table) {\n"
        "            $table->renameColumn('state', 'status');\n"
        "        });\n"
        "    }\n"
        "}\n", encoding="utf-8")
    produced = {s.canonical for s in extract("backend", root) if s.role == "produces"}
    assert "jobs.state" in produced
    assert "jobs.status" not in produced      # down() must not be replayed


def test_an_apostrophe_in_a_block_comment_does_not_flip_up_and_down(tmp_path):
    """Same failure mode as the `//` case, but for a `/* ... */` block comment — including one that
    spans multiple lines, so the comment state (like the quote state) must be threaded across lines
    too, not just reset per line."""
    root = tmp_path / "backend"
    mig = root / "database" / "migrations"
    mig.mkdir(parents=True)
    (mig / "2024_03_01_000000_rename.php").write_text(
        "<?php\n"
        "\n"
        "/*\n"
        " * This is Laravel's rename migration.\n"
        " */\n"
        "class RenameStatusOnJobsTable extends Migration\n"
        "{\n"
        "    public function up()\n"
        "    {\n"
        "        Schema::table('jobs', function (Blueprint $table) {\n"
        "            $table->renameColumn('status', 'state');\n"
        "        });\n"
        "    }\n"
        "\n"
        "    public function down()\n"
        "    {\n"
        "        Schema::table('jobs', function (Blueprint $table) {\n"
        "            $table->renameColumn('state', 'status');\n"
        "        });\n"
        "    }\n"
        "}\n", encoding="utf-8")
    produced = {s.canonical for s in extract("backend", root) if s.role == "produces"}
    assert "jobs.state" in produced
    assert "jobs.status" not in produced      # down() must not be replayed


def test_a_double_slash_inside_a_string_is_not_treated_as_a_comment(tmp_path):
    """The other direction of the same interaction: a `//` sequence inside a string literal (e.g. a
    URL default value) is string content, not the start of a line comment. Treating it as a comment
    would swallow the rest of the line — including a real renameColumn call — as if it were commentary
    that was never there, which is exactly the kind of over-eager comment-skipping this fix must not
    introduce while closing the apostrophe bug."""
    root = tmp_path / "backend"
    mig = root / "database" / "migrations"
    mig.mkdir(parents=True)
    (mig / "2024_03_01_000000_rename.php").write_text(
        "<?php\n"
        "class RenameStatusOnJobsTable extends Migration\n"
        "{\n"
        "    public function up()\n"
        "    {\n"
        "        Schema::table('jobs', function (Blueprint $table) {\n"
        "            $table->string('url')->default('https://example.com');"
        " $table->renameColumn('status', 'state');\n"
        "        });\n"
        "    }\n"
        "\n"
        "    public function down()\n"
        "    {\n"
        "        Schema::table('jobs', function (Blueprint $table) {\n"
        "            $table->renameColumn('state', 'status');\n"
        "        });\n"
        "    }\n"
        "}\n", encoding="utf-8")
    produced = {s.canonical for s in extract("backend", root) if s.role == "produces"}
    assert "jobs.state" in produced
    assert "jobs.status" not in produced      # down() must not be replayed
