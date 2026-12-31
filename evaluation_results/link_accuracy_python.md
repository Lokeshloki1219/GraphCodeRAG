# Are the Python links right?

Checked on 2026-12-29 with the Click and pytest copies in `data/repos/`.

| | Click | pytest |
|---|---|---|
| Calls | 497 | 1,889 |
| Instantiates, decorates | 80, 83 | 450, 44 |
| References | 441 | 2,130 |
| Imports, inheritance, contains | 388, 56, 375 | 1,782, 170, 1,908 |
| Calls outside the repo | 691 | 2,923 |
| Calls not resolved | 640 | 4,065 |
| Load without embedding | 0.51 s | 2.03 s |
| Neighbour lookup, median of 100 | 1.1 ms | 0.9 ms |
| File recall at 10, before and after | 0.789, 0.789 | 0.600, 0.600 |

Exact links did not change file recall on any of the 30 questions. What they add is following
calls across files, and answers to "who calls this?".

## Seven kinds of link

Creating an object and decorating used to be stored as calls and now have their own kinds.
References are new: names used without a call, such as type hints, `isinstance` checks and callbacks.

- I read a random sample of 80: 60 references, 10 decorators and 10 created objects. All 80 were
  right. Again there was one reader.
- For 424 of the 441 references in Click and 1,980 of the 2,130 in pytest, no other link joined the two.
- For `Context` in Click, `--callers` went from 0 places to 118, and `--impact` from 28 places
  within 3 steps to 228.
- Search does not follow references. The links it follows are the same as before.

A second independent review compared the references of 27 installed packages with Python's own
parser, and read 100 more links from 13 of them: all 100 were right. Comparing whole packages did
find one kind of wrong link: words of the descriptions in `Annotated[str, Doc("...")]` were taken
for type names. That gave 36 wrong references in FastAPI and Typer, and none in Click and pytest.
They are gone.

## Changes after the review

An independent review found gaps in the rules after the two samples below were read. This was
before the seven kinds, so "call" here includes creating and decorating. Compared with the links that were sampled:

- 367 links are new: 324 from creating an object to its constructor, 43 mostly from decorators
  without brackets (`@fixture`). I read 24 of the constructor links and about 30 of the others: all right.
- 2 links in pytest were wrong and are gone. In both, `cls` was a variable, not the class around
  it. They stayed inside one file, which the sample of 150 did not cover.
- Every other link is unchanged, including all 150 in the sample.

## Links that were stored: 150 of 150 right

A random sample (`random.seed(1)`) of the 1,994 links that join two different files of the repo.
For each one I read the line, the import or base class behind it, and the target. The full list
is at the end.

- One reader checked them, the same one who wrote the rules. A second reader has not.
- Only links between files were sampled. Links inside a file and links to outside packages were not.
- Number 13 is right on Windows only: Click picks that function by operating system.

## Calls that were not linked: 0 of 50 missed

A random sample of the 3,224 unresolved calls whose last part is also a name in the repo.
None breaks the rules. What they are:

- 18 are calls on a parameter with a declared type (`pytester: Pytester`, `config: Config`).
  Reading declared types is a later step and should link these.
- 1 calls `raw_terminal` in Click, which is defined inside an `if`. Functions inside `if` or `try`
  blocks at file level are not indexed, so there is nothing to link to.
- The other 31 are calls on local variables, on values kept in attributes, or on plain lists and
  dictionaries (`lines.append`), and names that only happen to exist in the repo as well.

## Known limits

- A reference through a variable is not found: `x = Context`, then `x`.
- Quoted type hints are read, except the text inside `Literal` and the descriptions in `Annotated`.
- A call or decorator through a local variable or parameter that reuses the name of a function in
  the file links to that function. References do not, except for a few rare forms, such as a name
  given a value in a class body.
- `self.name` links to the member of the base class even if the class gives `name` another value in its body.
- With several base classes, the first one is searched to its end before the next. Python can choose differently when both share a base class.
- A call links to the method of the declared class, not to subclasses that override it.
- Calls through variables without a declared type are not linked.

## The 150 links

Read before the seven kinds: some marked CALLS are now INSTANTIATES or DECORATES.

| # | Repo | Kind | From | To |
|---|---|---|---|---|
| 1 | click | CALLS | `examples/aliases/aliases.py:62` AliasedGroup.get_command | `src/click/core.py:1813` Group.list_commands |
| 2 | click | CALLS | `examples/completion/completion.py:13` ls | `src/click/decorators.py:352` option |
| 3 | click | CALLS | `examples/complex/complex/commands/cmd_init.py:7` cli | `src/click/types.py:879` Path |
| 4 | click | CALLS | `examples/complex/complex/commands/cmd_init.py:13` cli | `src/click/utils.py:410` format_filename |
| 5 | click | CALLS | `examples/imagepipe/imagepipe.py:79` open_cmd | `src/click/types.py:879` Path |
| 6 | click | CALLS | `examples/imagepipe/imagepipe.py:132` resize_cmd | `src/click/decorators.py:352` option |
| 7 | click | CALLS | `examples/imagepipe/imagepipe.py:141` resize_cmd | `src/click/utils.py:225` echo |
| 8 | click | CALLS | `examples/imagepipe/imagepipe.py:147` crop_cmd | `src/click/decorators.py:352` option |
| 9 | click | CALLS | `examples/imagepipe/imagepipe.py:175` convert_rotation | `src/click/exceptions.py:95` BadParameter |
| 10 | click | CALLS | `examples/imagepipe/imagepipe.py:246` emboss_cmd | `src/click/utils.py:225` echo |
| 11 | click | CALLS | `examples/naval/naval.py:52` mine_set | `src/click/decorators.py:324` argument |
| 12 | click | CALLS | `examples/termui/termui.py:111` locate | `src/click/decorators.py:324` argument |
| 13 | click | CALLS | `src/click/_compat.py:352` get_text_stderr | `src/click/_winconsole.py:276` _get_windows_console_stream |
| 14 | click | CALLS | `src/click/_termui_impl.py:254` ProgressBar.render_progress | `src/click/_compat.py:568` term_len |
| 15 | click | CALLS | `src/click/core.py:1447` Command.main | `src/click/utils.py:225` echo |
| 16 | click | CALLS | `src/click/formatting.py:59` wrap_text | `src/click/_textwrap.py:8` TextWrapper |
| 17 | click | CALLS | `src/click/parser.py:441` _OptionParser._get_value_from_state | `src/click/exceptions.py:242` BadOptionUsage |
| 18 | click | CALLS | `src/click/termui.py:248` confirm | `src/click/utils.py:225` echo |
| 19 | click | CALLS | `src/click/termui.py:512` clear | `src/click/utils.py:225` echo |
| 20 | click | CALLS | `src/click/utils.py:136` LazyFile.__init__ | `src/click/_compat.py:371` open_stream |
| 21 | click | CALLS | `tests/typing/typing_aliased_group.py:31` cli | `src/click/decorators.py:168` command |
| 22 | click | CALLS | `tests/typing/typing_simple_example.py:8` hello | `src/click/decorators.py:168` command |
| 23 | click | CALLS | `tests/typing/typing_version_option.py:10` hello | `src/click/decorators.py:168` command |
| 24 | click | IMPORTS | `examples/colors/colors.py:1` module_level | `src/click/__init__.py:1` module_level |
| 25 | click | IMPORTS | `src/click/__init__.py:41` module_level | `src/click/termui.py:501` clear |
| 26 | click | IMPORTS | `src/click/__init__.py:56` module_level | `src/click/types.py:754` File |
| 27 | click | IMPORTS | `src/click/__init__.py:79` module_level | `src/click/core.py:1525` _BaseCommand |
| 28 | click | IMPORTS | `src/click/core.py:28` module_level | `src/click/exceptions.py:137` MissingParameter |
| 29 | click | IMPORTS | `src/click/core.py:34` module_level | `src/click/globals.py:44` push_context |
| 30 | click | IMPORTS | `src/click/parser.py:38` module_level | `src/click/exceptions.py:56` UsageError |
| 31 | click | IMPORTS | `src/click/parser.py:45` module_level | `src/click/core.py:2671` Option |
| 32 | click | IMPORTS | `tests/typing/typing_group_kw_options.py:3` module_level | `src/click/__init__.py:1` module_level |
| 33 | click | IMPORTS | `tests/typing/typing_options.py:5` module_level | `src/click/__init__.py:1` module_level |
| 34 | click | IMPORTS | `tests/typing/typing_progressbar.py:6` module_level | `src/click/_termui_impl.py:43` ProgressBar |
| 35 | pytest | CALLS | `bench/manyparam.py:6` foo | `src/_pytest/fixtures.py:1390` fixture |
| 36 | pytest | CALLS | `src/_pytest/_code/code.py:1039` FormattedExcinfo.repr_locals | `src/_pytest/_io/saferepr.py:124` saferepr |
| 37 | pytest | CALLS | `src/_pytest/assertion/util.py:602` _notin_text | `src/_pytest/_io/saferepr.py:124` saferepr |
| 38 | pytest | CALLS | `src/_pytest/cacheprovider.py:541` pytest_cmdline_main | `src/_pytest/main.py:317` wrap_session |
| 39 | pytest | CALLS | `src/_pytest/config/__init__.py:716` PytestPluginManager._importconftest | `src/_pytest/pathlib.py:502` import_path |
| 40 | pytest | CALLS | `src/_pytest/doctest.py:373` DoctestItem.repr_failure | `src/_pytest/_code/code.py:548` ExceptionInfo.from_exc_info |
| 41 | pytest | CALLS | `src/_pytest/fixtures.py:851` SubRequest._format_fixturedef_line | `src/_pytest/_code/code.py:1481` getfslineno |
| 42 | pytest | CALLS | `src/_pytest/fixtures.py:1932` FixtureManager.parsefactories | `src/_pytest/compat.py:236` safe_getattr |
| 43 | pytest | CALLS | `src/_pytest/fixtures.py:2003` _pretty_fixture_path | `src/_pytest/pathlib.py:1010` bestrelpath |
| 44 | pytest | CALLS | `src/_pytest/legacypath.py:298` LegacyTmpdirPlugin.tmpdir_factory | `src/_pytest/fixtures.py:1390` fixture |
| 45 | pytest | CALLS | `src/_pytest/main.py:531` _bestrelpath_cache.__missing__ | `src/_pytest/pathlib.py:1010` bestrelpath |
| 46 | pytest | CALLS | `src/_pytest/main.py:569` Dir.collect | `src/_pytest/pathlib.py:941` scandir |
| 47 | pytest | CALLS | `src/_pytest/mark/__init__.py:275` _parse_expression | `src/_pytest/mark/expression.py:324` Expression.compile |
| 48 | pytest | CALLS | `src/_pytest/nodes.py:103` NodeMeta._create | `src/_pytest/compat.py:68` signature |
| 49 | pytest | CALLS | `src/_pytest/pytester.py:1000` Pytester.getnode | `src/_pytest/main.py:629` Session.from_config |
| 50 | pytest | CALLS | `src/_pytest/python.py:225` pytest_pycollect_makeitem | `src/_pytest/compat.py:253` safe_isclass |
| 51 | pytest | CALLS | `src/_pytest/python.py:237` pytest_pycollect_makeitem | `src/_pytest/warning_types.py:40` PytestCollectionWarning |
| 52 | pytest | CALLS | `src/_pytest/python.py:294` PyobjMixin.obj | `src/_pytest/mark/structures.py:420` get_unpacked_marks |
| 53 | pytest | CALLS | `src/_pytest/python.py:364` PyCollector.isnosetest | `src/_pytest/compat.py:236` safe_getattr |
| 54 | pytest | CALLS | `src/_pytest/python.py:1352` Metafunc.parametrize | `src/_pytest/fixtures.py:1546` _resolve_args_directness |
| 55 | pytest | CALLS | `src/_pytest/runner.py:363` CallInfo.from_call | `src/_pytest/_code/code.py:565` ExceptionInfo.from_current |
| 56 | pytest | CALLS | `src/_pytest/subtests.py:108` SubtestReport._from_json | `src/_pytest/reports.py:231` BaseReport._from_json |
| 57 | pytest | CALLS | `src/_pytest/terminal.py:849` TerminalReporter.pytest_sessionstart | `src/_pytest/timing.py:24` Instant |
| 58 | pytest | CALLS | `src/_pytest/unittest.py:366` TestCaseFunction.runtest | `src/_pytest/debugging.py:330` maybe_wrap_pytest_function_for_tracing |
| 59 | pytest | CALLS | `testing/example_scripts/issue_519.py:17` checked_order | `src/_pytest/fixtures.py:1390` fixture |
| 60 | pytest | CALLS | `testing/python/approx.py:67` assert_approx_raises_regex | `src/_pytest/python_api.py:561` approx |
| 61 | pytest | CALLS | `testing/python/approx.py:386` TestApprox.test_repr_nd_array | `src/_pytest/python_api.py:561` approx |
| 62 | pytest | CALLS | `testing/python/approx.py:389` TestApprox.test_bool | `src/_pytest/raises.py:104` raises |
| 63 | pytest | CALLS | `testing/python/approx.py:924` TestApprox.test_expected_value_type_error | `src/_pytest/mark/__init__.py:49` param |
| 64 | pytest | CALLS | `testing/python/approx.py:997` TestApprox.test_numpy_array_with_scalar | `src/_pytest/outcomes.py:198` importorskip |
| 65 | pytest | CALLS | `testing/python/approx.py:1027` TestApprox.test_generic_ordered_sequence | `src/_pytest/python_api.py:561` approx |
| 66 | pytest | CALLS | `testing/python/approx.py:1058` TestApprox.test_approx_dicts_with_mismatch_on_keys | `src/_pytest/raises.py:104` raises |
| 67 | pytest | CALLS | `testing/python/collect.py:1116` TestTracebackCutting.test_skip_simple | `src/_pytest/raises.py:104` raises |
| 68 | pytest | CALLS | `testing/python/metafunc.py:434` TestMetafunc.test_notset_idval | `src/_pytest/python.py:866` IdMaker |
| 69 | pytest | CALLS | `testing/python/metafunc.py:470` TestMetafunc.test_idmaker_native_strings | `src/_pytest/python.py:866` IdMaker |
| 70 | pytest | CALLS | `testing/python/metafunc.py:579` TestMetafunc.test_idmaker_idfn_unique_names | `src/_pytest/mark/__init__.py:49` param |
| 71 | pytest | CALLS | `testing/python/metafunc.py:2375` TestHiddenParam.test_multiple_hidden_param_is_forbidden_idmaker | `src/_pytest/mark/__init__.py:49` param |
| 72 | pytest | CALLS | `testing/python/raises.py:34` TestRaises.test_raises_does_not_allow_none | `src/_pytest/raises.py:104` raises |
| 73 | pytest | CALLS | `testing/python/raises.py:265` TestRaises.test_raises_cyclic_reference | `src/_pytest/raises.py:714` RaisesGroup |
| 74 | pytest | CALLS | `testing/python/raises.py:400` TestRaises.test_expected_exception_is_not_a_baseexception | `src/_pytest/raises.py:104` raises |
| 75 | pytest | CALLS | `testing/python/raises_group.py:154` test_flatten_subgroups | `src/_pytest/raises.py:714` RaisesGroup |
| 76 | pytest | CALLS | `testing/python/raises_group.py:414` test_check | `src/_pytest/raises.py:300` repr_callable |
| 77 | pytest | CALLS | `testing/python/raises_group.py:452` test_unwrapped_match_check | `src/_pytest/raises.py:714` RaisesGroup |
| 78 | pytest | CALLS | `testing/python/raises_group.py:704` test_message_indent | `src/_pytest/raises.py:714` RaisesGroup |
| 79 | pytest | CALLS | `testing/python/raises_group.py:1124` test_raisesexc_match | `src/_pytest/raises.py:522` RaisesExc |
| 80 | pytest | CALLS | `testing/typing_raises_group.py:108` raisesgroup_check_type_narrowing | `src/_pytest/raises.py:714` RaisesGroup |
| 81 | pytest | CALLS | `testing/typing_raises_group.py:149` check_nested_raisesgroups_contextmanager | `src/_pytest/raises.py:714` RaisesGroup |
| 82 | pytest | CALLS | `testing/typing_raises_group.py:238` check_check_typing | `src/_pytest/raises.py:714` RaisesGroup |
| 83 | pytest | IMPORTS | `src/_pytest/_code/__init__.py:13` module_level | `src/_pytest/_code/source.py:16` Source |
| 84 | pytest | IMPORTS | `src/_pytest/assertion/__init__.py:18` module_level | `src/_pytest/config/argparsing.py:24` Parser |
| 85 | pytest | IMPORTS | `src/_pytest/assertion/util.py:23` module_level | `src/_pytest/_io/saferepr.py:139` saferepr_unlimited |
| 86 | pytest | IMPORTS | `src/_pytest/cacheprovider.py:32` module_level | `src/_pytest/nodes.py:629` Directory |
| 87 | pytest | IMPORTS | `src/_pytest/capture.py:42` module_level | `src/_pytest/nodes.py:647` Item |
| 88 | pytest | IMPORTS | `src/_pytest/config/__init__.py:64` module_level | `src/_pytest/config/argparsing.py:24` Parser |
| 89 | pytest | IMPORTS | `src/_pytest/config/argparsing.py:15` module_level | `src/_pytest/config/exceptions.py:6` UsageError |
| 90 | pytest | IMPORTS | `src/_pytest/doctest.py:25` module_level | `src/_pytest/outcomes.py:1` module_level |
| 91 | pytest | IMPORTS | `src/_pytest/doctest.py:32` module_level | `src/_pytest/config/argparsing.py:24` Parser |
| 92 | pytest | IMPORTS | `src/_pytest/doctest.py:42` module_level | `src/_pytest/warning_types.py:13` PytestWarning |
| 93 | pytest | IMPORTS | `src/_pytest/fixtures.py:46` module_level | `src/_pytest/compat.py:229` getimfunc |
| 94 | pytest | IMPORTS | `src/_pytest/fixtures.py:54` module_level | `src/_pytest/config/__init__.py:998` Config |
| 95 | pytest | IMPORTS | `src/_pytest/fixtures.py:55` module_level | `src/_pytest/config/__init__.py:99` ExitCode |
| 96 | pytest | IMPORTS | `src/_pytest/helpconfig.py:16` module_level | `src/_pytest/config/argparsing.py:24` Parser |
| 97 | pytest | IMPORTS | `src/_pytest/hookspec.py:41` module_level | `src/_pytest/runner.py:291` CallInfo |
| 98 | pytest | IMPORTS | `src/_pytest/junitxml.py:27` module_level | `src/_pytest/fixtures.py:402` FixtureRequest |
| 99 | pytest | IMPORTS | `src/_pytest/junitxml.py:29` module_level | `src/_pytest/stash.py:16` StashKey |
| 100 | pytest | IMPORTS | `src/_pytest/legacypath.py:21` module_level | `src/_pytest/config/__init__.py:417` PytestPluginManager |
| 101 | pytest | IMPORTS | `src/_pytest/legacypath.py:29` module_level | `src/_pytest/nodes.py:119` Node |
| 102 | pytest | IMPORTS | `src/_pytest/logging.py:35` module_level | `src/_pytest/config/exceptions.py:6` UsageError |
| 103 | pytest | IMPORTS | `src/_pytest/logging.py:41` module_level | `src/_pytest/stash.py:16` StashKey |
| 104 | pytest | IMPORTS | `src/_pytest/main.py:37` module_level | `src/_pytest/outcomes.py:1` module_level |
| 105 | pytest | IMPORTS | `src/_pytest/mark/__init__.py:12` module_level | `src/_pytest/mark/expression.py:310` Expression |
| 106 | pytest | IMPORTS | `src/_pytest/mark/__init__.py:13` module_level | `src/_pytest/mark/structures.py:45` _HiddenParam |
| 107 | pytest | IMPORTS | `src/_pytest/mark/__init__.py:22` module_level | `src/_pytest/compat.py:1` module_level |
| 108 | pytest | IMPORTS | `src/_pytest/mark/__init__.py:25` module_level | `src/_pytest/config/__init__.py:1` module_level |
| 109 | pytest | IMPORTS | `src/_pytest/mark/__init__.py:28` module_level | `src/_pytest/stash.py:16` StashKey |
| 110 | pytest | IMPORTS | `src/_pytest/mark/structures.py:26` module_level | `src/_pytest/compat.py:44` NotSetType |
| 111 | pytest | IMPORTS | `src/_pytest/mark/structures.py:28` module_level | `src/_pytest/deprecated.py:97` check_ispytest |
| 112 | pytest | IMPORTS | `src/_pytest/nodes.py:28` module_level | `src/_pytest/_code/code.py:355` Traceback |
| 113 | pytest | IMPORTS | `src/_pytest/pytester.py:48` module_level | `src/_pytest/config/__init__.py:99` ExitCode |
| 114 | pytest | IMPORTS | `src/_pytest/pytester.py:65` module_level | `src/_pytest/reports.py:456` CollectReport |
| 115 | pytest | IMPORTS | `src/_pytest/pytester.py:504` module_level | `src/_pytest/config/__init__.py:313` get_config |
| 116 | pytest | IMPORTS | `src/_pytest/python.py:45` module_level | `src/_pytest/compat.py:219` get_real_func |
| 117 | pytest | IMPORTS | `src/_pytest/python.py:65` module_level | `src/_pytest/mark/structures.py:1` module_level |
| 118 | pytest | IMPORTS | `src/_pytest/raises.py:21` module_level | `src/_pytest/_code/code.py:464` stringify_exception |
| 119 | pytest | IMPORTS | `src/_pytest/reports.py:33` module_level | `src/_pytest/nodes.py:491` Collector |
| 120 | pytest | IMPORTS | `src/_pytest/runner.py:32` module_level | `src/_pytest/nodes.py:647` Item |
| 121 | pytest | IMPORTS | `src/_pytest/setuponly.py:5` module_level | `src/_pytest/_io/saferepr.py:124` saferepr |
| 122 | pytest | IMPORTS | `src/_pytest/setuponly.py:9` module_level | `src/_pytest/fixtures.py:1012` FixtureDef |
| 123 | pytest | IMPORTS | `src/_pytest/stepwise.py:11` module_level | `src/_pytest/config/__init__.py:998` Config |
| 124 | pytest | IMPORTS | `src/_pytest/stepwise.py:13` module_level | `src/_pytest/main.py:588` Session |
| 125 | pytest | IMPORTS | `src/_pytest/subtests.py:30` module_level | `src/_pytest/fixtures.py:1390` fixture |
| 126 | pytest | IMPORTS | `src/_pytest/subtests.py:39` module_level | `src/_pytest/stash.py:16` StashKey |
| 127 | pytest | IMPORTS | `src/_pytest/terminal.py:45` module_level | `src/_pytest/config/__init__.py:99` ExitCode |
| 128 | pytest | IMPORTS | `src/_pytest/threadexception.py:14` module_level | `src/_pytest/nodes.py:647` Item |
| 129 | pytest | IMPORTS | `src/_pytest/threadexception.py:15` module_level | `src/_pytest/stash.py:16` StashKey |
| 130 | pytest | IMPORTS | `src/_pytest/tmpdir.py:29` module_level | `src/_pytest/config/argparsing.py:24` Parser |
| 131 | pytest | IMPORTS | `src/_pytest/unittest.py:24` module_level | `src/_pytest/config/__init__.py:1` module_level |
| 132 | pytest | IMPORTS | `src/_pytest/unittest.py:29` module_level | `src/_pytest/outcomes.py:1` module_level |
| 133 | pytest | IMPORTS | `src/_pytest/unittest.py:36` module_level | `src/_pytest/runner.py:291` CallInfo |
| 134 | pytest | IMPORTS | `src/_pytest/unraisableexception.py:16` module_level | `src/_pytest/tracemalloc.py:4` tracemalloc_message |
| 135 | pytest | IMPORTS | `src/_pytest/warnings.py:16` module_level | `src/_pytest/terminal.py:378` TerminalReporter |
| 136 | pytest | IMPORTS | `src/_pytest/warnings.py:18` module_level | `src/pytest/__init__.py:1` module_level |
| 137 | pytest | IMPORTS | `src/pytest/__init__.py:37` module_level | `src/_pytest/mark/structures.py:246` Mark |
| 138 | pytest | IMPORTS | `src/pytest/__init__.py:41` module_level | `src/_pytest/mark/__init__.py:49` param |
| 139 | pytest | IMPORTS | `src/pytest/__init__.py:44` module_level | `src/_pytest/nodes.py:629` Directory |
| 140 | pytest | IMPORTS | `src/pytest/__init__.py:54` module_level | `src/_pytest/pytester.py:648` Pytester |
| 141 | pytest | IMPORTS | `src/pytest/__init__.py:61` module_level | `src/_pytest/python.py:640` Package |
| 142 | pytest | IMPORTS | `src/pytest/__init__.py:71` module_level | `src/_pytest/runner.py:291` CallInfo |
| 143 | pytest | IMPORTS | `src/pytest/__init__.py:77` module_level | `src/_pytest/terminal.py:378` TerminalReporter |
| 144 | pytest | IMPORTS | `testing/python/collect.py:11` module_level | `src/_pytest/main.py:588` Session |
| 145 | pytest | IMPORTS | `testing/python/collect.py:13` module_level | `src/_pytest/nodes.py:491` Collector |
| 146 | pytest | IMPORTS | `testing/python/collect.py:15` module_level | `src/_pytest/python.py:746` Class |
| 147 | pytest | IMPORTS | `testing/python/fixtures.py:18` module_level | `src/pytest/__init__.py:1` module_level |
| 148 | pytest | IMPORTS | `testing/python/metafunc.py:18` module_level | `src/_pytest/python.py:1` module_level |
| 149 | pytest | IMPORTS | `testing/python/metafunc.py:21` module_level | `src/_pytest/outcomes.py:1` module_level |
| 150 | pytest | INHERITS | `src/_pytest/doctest.py:500` DoctestModule | `src/_pytest/python.py:557` Module |
