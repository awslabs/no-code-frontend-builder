# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for code_validator/reflection.py.

Covers the pure helpers (deduplicate_issues, build_fix_prompt, _build_summary),
the shape of verdict_to_dict, the run_code_validation orchestrator with all
five checks mocked, and run_reflection_loop with validation and the Kiro fix
pass mocked. Nothing here shells out or touches the filesystem.
"""

import json
from datetime import datetime
from unittest.mock import patch

import pytest

import settings_service
from code_validator.models import (
    CheckResult,
    CriticIssue,
    CriticParams,
    CriticVerdict,
    verdict_to_dict,
)
from code_validator.reflection import (
    _MAX_PROMPT_CHARS,
    _build_summary,
    build_fix_prompt,
    deduplicate_issues,
    run_code_validation,
    run_reflection_loop,
)


def _issue(
    file='src/App.tsx',
    line=5,
    severity='error',
    category='typescript',
    message='boom',
    suggested_fix=None,
) -> CriticIssue:
    return CriticIssue(
        file=file, line=line, severity=severity, category=category,
        message=message, suggested_fix=suggested_fix,
    )


# ---------------------------------------------------------------------------
# deduplicate_issues
# ---------------------------------------------------------------------------

class TestDeduplicateIssues:
    def test_empty_input(self):
        assert deduplicate_issues([]) == []

    def test_identical_issues_collapse_to_one(self):
        a = _issue()
        b = _issue()
        result = deduplicate_issues([a, b, a])
        assert result == [a]

    def test_same_message_different_line_stays_separate(self):
        a = _issue(line=5)
        b = _issue(line=6)
        assert deduplicate_issues([a, b]) == [a, b]

    def test_same_message_different_file_stays_separate(self):
        a = _issue(file='src/A.tsx')
        b = _issue(file='src/B.tsx')
        assert deduplicate_issues([a, b]) == [a, b]

    def test_same_location_different_message_stays_separate(self):
        a = _issue(message='Cannot find name x')
        b = _issue(message='Cannot find name y')
        assert deduplicate_issues([a, b]) == [a, b]

    def test_file_level_and_line_issue_stay_separate(self):
        a = _issue(line=None)
        b = _issue(line=1)
        assert deduplicate_issues([a, b]) == [a, b]

    def test_duplicate_with_more_specific_category_wins(self):
        # tsc and the import checker report the same location + message; the
        # import-export category is more specific and must win regardless of
        # arrival order.
        generic = _issue(category='typescript')
        specific = _issue(category='import-export')
        assert deduplicate_issues([generic, specific])[0].category == 'import-export'
        assert deduplicate_issues([specific, generic])[0].category == 'import-export'

    def test_more_specific_duplicate_keeps_existing_suggested_fix(self):
        generic = _issue(category='typescript', suggested_fix='add the export')
        specific = _issue(category='import-export', suggested_fix=None)
        (merged,) = deduplicate_issues([generic, specific])
        assert merged.category == 'import-export'
        assert merged.suggested_fix == 'add the export'

    def test_more_specific_duplicate_supplies_fix_when_existing_has_none(self):
        generic = _issue(category='typescript', suggested_fix=None)
        specific = _issue(category='import-export', suggested_fix='add the export')
        (merged,) = deduplicate_issues([generic, specific])
        assert merged.suggested_fix == 'add the export'

    def test_less_specific_duplicate_only_contributes_missing_fix(self):
        specific = _issue(category='route', suggested_fix=None)
        generic = _issue(category='diagnostic', suggested_fix='use <Route path=...>')
        (merged,) = deduplicate_issues([specific, generic])
        assert merged.category == 'route'
        assert merged.suggested_fix == 'use <Route path=...>'

    def test_less_specific_duplicate_never_overwrites_existing_fix(self):
        specific = _issue(category='route', suggested_fix='first fix')
        generic = _issue(category='diagnostic', suggested_fix='second fix')
        (merged,) = deduplicate_issues([specific, generic])
        assert merged.suggested_fix == 'first fix'

    def test_equal_specificity_keeps_first_seen(self):
        first = _issue(category='route', suggested_fix='from route')
        second = _issue(category='mock-data', suggested_fix='from mock')
        (merged,) = deduplicate_issues([first, second])
        assert merged.category == 'route'
        assert merged.suggested_fix == 'from route'

    def test_unknown_category_ranks_below_known_ones(self):
        unknown = _issue(category='mystery')
        known = _issue(category='typescript')
        assert deduplicate_issues([unknown, known])[0].category == 'typescript'

    def test_errors_sorted_before_warnings(self):
        w1 = _issue(line=1, severity='warning')
        e1 = _issue(line=2, severity='error')
        w2 = _issue(line=3, severity='warning')
        e2 = _issue(line=4, severity='error')
        assert deduplicate_issues([w1, e1, w2, e2]) == [e1, e2, w1, w2]

    def test_ordering_is_stable_within_severity(self):
        # Errors keep their first-seen order; so do warnings. A sort keyed
        # on anything other than severity would reorder these.
        issues = [
            _issue(file='src/Z.tsx', line=9, severity='error'),
            _issue(file='src/A.tsx', line=1, severity='error'),
            _issue(file='src/M.tsx', line=5, severity='warning'),
            _issue(file='src/B.tsx', line=2, severity='warning'),
        ]
        assert deduplicate_issues(issues) == issues

    def test_input_list_is_not_mutated(self):
        issues = [_issue(severity='warning'), _issue(line=2, severity='error')]
        snapshot = list(issues)
        deduplicate_issues(issues)
        assert issues == snapshot


# ---------------------------------------------------------------------------
# build_fix_prompt
# ---------------------------------------------------------------------------

def _verdict_dict(issues: list[dict]) -> dict:
    return {'status': 'fail' if issues else 'pass', 'issues': issues}


def _issue_dict(file='src/App.tsx', line=5, severity='error', message='boom', suggested_fix=None):
    return {
        'file': file, 'line': line, 'severity': severity,
        'category': 'typescript', 'message': message,
        'suggested_fix': suggested_fix,
    }


class TestBuildFixPrompt:
    def test_zero_issues_yields_only_the_instruction_header(self):
        prompt = build_fix_prompt(_verdict_dict([]), 1)
        assert prompt.startswith('Fix ONLY the issues listed below.')
        assert '## ' not in prompt
        assert '- [' not in prompt

    def test_each_issue_contributes_file_line_and_message(self):
        prompt = build_fix_prompt(_verdict_dict([
            _issue_dict(file='src/App.tsx', line=5, message='Cannot find name foo'),
            _issue_dict(file='src/Nav.tsx', line=12, message='Unused import bar'),
        ]), 1)
        assert '## src/App.tsx' in prompt
        assert '- [ERROR] (line 5) Cannot find name foo' in prompt
        assert '## src/Nav.tsx' in prompt
        assert '- [ERROR] (line 12) Unused import bar' in prompt

    def test_issues_grouped_under_one_heading_per_file(self):
        prompt = build_fix_prompt(_verdict_dict([
            _issue_dict(file='src/App.tsx', line=1, message='first'),
            _issue_dict(file='src/Other.tsx', line=1, message='other'),
            _issue_dict(file='src/App.tsx', line=2, message='second'),
        ]), 1)
        assert prompt.count('## src/App.tsx') == 1
        app_block = prompt.split('## src/App.tsx', 1)[1].split('## src/Other.tsx', 1)[0]
        assert 'first' in app_block and 'second' in app_block

    def test_file_level_issue_is_labelled_file_level(self):
        prompt = build_fix_prompt(_verdict_dict([_issue_dict(line=None, message='no default export')]), 1)
        assert '(file-level) no default export' in prompt
        assert 'line None' not in prompt

    def test_suggested_fix_is_rendered_when_present(self):
        prompt = build_fix_prompt(_verdict_dict([
            _issue_dict(message='missing export', suggested_fix='export default App'),
        ]), 1)
        assert 'Suggested fix: export default App' in prompt

    def test_suggested_fix_line_absent_when_none(self):
        prompt = build_fix_prompt(_verdict_dict([_issue_dict(suggested_fix=None)]), 1)
        assert 'Suggested fix' not in prompt

    def test_errors_appear_before_warnings(self):
        prompt = build_fix_prompt(_verdict_dict([
            _issue_dict(file='src/W.tsx', severity='warning', message='warn me'),
            _issue_dict(file='src/E.tsx', severity='error', message='err me'),
        ]), 1)
        assert prompt.index('[ERROR] (line 5) err me') < prompt.index('[WARNING] (line 5) warn me')

    def test_first_iteration_has_no_retry_notice(self):
        prompt = build_fix_prompt(_verdict_dict([_issue_dict()]), 1)
        assert 'fix attempt' not in prompt

    def test_later_iterations_name_the_attempt_number(self):
        prompt = build_fix_prompt(_verdict_dict([_issue_dict()]), 3)
        assert 'This is fix attempt 3.' in prompt
        assert 'Previous attempts did not resolve all issues.' in prompt

    def test_prompt_within_limit_is_returned_untruncated(self):
        prompt = build_fix_prompt(_verdict_dict([
            _issue_dict(severity='error', message='e'),
            _issue_dict(severity='warning', message='w'),
        ]), 1)
        assert len(prompt) < _MAX_PROMPT_CHARS
        assert '[WARNING]' in prompt

    def test_warnings_dropped_first_when_over_limit(self):
        # Errors alone fit; errors + warnings do not. Every warning must go
        # and every error must survive.
        errors = [
            _issue_dict(file=f'src/E{i}.tsx', line=1, severity='error', message='x' * 100)
            for i in range(40)
        ]
        warnings = [
            _issue_dict(file=f'src/W{i}.tsx', line=1, severity='warning', message='y' * 100)
            for i in range(40)
        ]
        prompt = build_fix_prompt(_verdict_dict(errors + warnings), 1)
        assert len(prompt) <= _MAX_PROMPT_CHARS
        assert '[WARNING]' not in prompt
        assert prompt.count('[ERROR]') == 40

    def test_error_block_is_hard_trimmed_when_errors_alone_exceed_limit(self):
        errors = [
            _issue_dict(file=f'src/E{i}.tsx', line=1, severity='error', message='x' * 200)
            for i in range(80)
        ]
        prompt = build_fix_prompt(_verdict_dict(errors), 1)
        assert len(prompt) == _MAX_PROMPT_CHARS
        assert prompt.startswith('Fix ONLY the issues listed below.')
        assert '## src/E0.tsx' in prompt

    def test_missing_optional_fields_use_defaults(self):
        # Client-supplied dicts may lack keys; the renderer must not KeyError.
        prompt = build_fix_prompt({'issues': [{'severity': 'error'}]}, 1)
        assert '## <unknown>' in prompt
        assert '- [ERROR] (file-level) ' in prompt


# ---------------------------------------------------------------------------
# _build_summary and verdict_to_dict
# ---------------------------------------------------------------------------

def _check(name='tsc', passed=True, issue_count=0) -> CheckResult:
    return CheckResult(check=name, passed=passed, issue_count=issue_count, duration_ms=1.5)


class TestBuildSummary:
    def test_no_issues_reports_all_checks_passed(self):
        checks = [_check('tsc'), _check('routes'), _check('mock-data')]
        assert _build_summary([], checks) == 'All 3 checks passed with no issues.'

    def test_single_error_uses_singular(self):
        checks = [_check('tsc', passed=False, issue_count=1), _check('routes')]
        summary = _build_summary([_issue(severity='error')], checks)
        assert summary == '1/2 checks passed. 1 error.'

    def test_plural_errors_and_warnings(self):
        checks = [
            _check('tsc', passed=False, issue_count=2),
            _check('routes'),
            _check('stub-handlers', passed=False, issue_count=3),
        ]
        issues = [
            _issue(line=1), _issue(line=2),
            _issue(line=3, severity='warning'),
            _issue(line=4, severity='warning'),
            _issue(line=5, severity='warning'),
        ]
        assert _build_summary(issues, checks) == '1/3 checks passed. 2 errors. 3 warnings.'

    def test_warnings_only_omits_error_clause(self):
        checks = [_check('stub-handlers', passed=False, issue_count=1)]
        summary = _build_summary([_issue(severity='warning')], checks)
        assert summary == '0/1 checks passed. 1 warning.'


class TestVerdictToDict:
    def test_serializes_nested_dataclasses_to_plain_dicts(self):
        verdict = CriticVerdict(
            status='fail',
            issues=[_issue(suggested_fix='do it')],
            summary='0/1 checks passed. 1 error.',
            checks_run=[_check('tsc', passed=False, issue_count=1)],
            timestamp='2026-09-25T00:00:00+00:00',
            iteration_number=2,
        )
        result = verdict_to_dict(verdict)
        assert result == {
            'status': 'fail',
            'issues': [{
                'file': 'src/App.tsx', 'line': 5, 'severity': 'error',
                'category': 'typescript', 'message': 'boom', 'suggested_fix': 'do it',
            }],
            'summary': '0/1 checks passed. 1 error.',
            'checks_run': [{'check': 'tsc', 'passed': False, 'issue_count': 1, 'duration_ms': 1.5,
                            'not_checked': None}],
            'timestamp': '2026-09-25T00:00:00+00:00',
            'iteration_number': 2,
        }
        # Plain dict, no dataclass instances left for json.dumps to choke on.
        assert type(result['issues'][0]) is dict
        assert type(result['checks_run'][0]) is dict

    def test_round_trips_into_build_fix_prompt(self):
        verdict = CriticVerdict(
            status='fail',
            issues=[_issue(file='src/X.tsx', line=7, message='bad thing')],
            summary='s', checks_run=[], timestamp='t', iteration_number=1,
        )
        prompt = build_fix_prompt(verdict_to_dict(verdict), 1)
        assert '## src/X.tsx' in prompt
        assert '(line 7) bad thing' in prompt


# ---------------------------------------------------------------------------
# run_code_validation
# ---------------------------------------------------------------------------

CHECK_NAMES = ['tsc', 'import-export', 'routes', 'mock-data', 'stub-handlers']


@pytest.fixture
def checks():
    """Patch the five diagnostic checks at their import site in reflection.py.

    Defaults make every check pass; individual tests override return_value or
    side_effect. Yields a dict keyed by the patched function name.
    """
    with (
        patch('code_validator.reflection.run_tsc_check') as tsc,
        patch('code_validator.reflection.check_import_export_consistency') as ie,
        patch('code_validator.reflection.validate_route_definitions') as routes,
        patch('code_validator.reflection.validate_mock_data_shapes') as mock_data,
        patch('code_validator.reflection.detect_stub_handlers') as stubs,
    ):
        tsc.return_value = {'success': True, 'errors': []}
        ie.return_value = []
        routes.return_value = []
        mock_data.return_value = []
        stubs.return_value = []
        yield {
            'tsc': tsc, 'ie': ie,
            'routes': routes, 'mock_data': mock_data, 'stubs': stubs,
        }


ALL_KINDS_OF_FILES = [
    'src/App.tsx',          # routes (App.tsx) + stubs (.tsx)
    'src/routes/index.ts',  # routes ('route') + stubs (.ts)
    'src/mockData.ts',      # mock-data ('mock', 'data') + stubs (.ts)
    'src/fixtures.json',    # mock-data ('fixture') only
    'README.md',            # none of the filtered checks
]


def _params(files=None, iteration=1, project_path='/proj', build_scope='ui-only') -> CriticParams:
    return CriticParams(
        modified_files=list(ALL_KINDS_OF_FILES if files is None else files),
        project_path=project_path,
        build_scope=build_scope,
        iteration=iteration,
    )


class TestRunCodeValidationAggregate:
    def test_all_checks_pass_yields_pass_verdict_with_five_results(self, checks):
        verdict = run_code_validation(_params(iteration=4))

        assert verdict.status == 'pass'
        assert verdict.issues == []
        assert [c.check for c in verdict.checks_run] == CHECK_NAMES
        assert all(c.passed for c in verdict.checks_run)
        assert all(c.issue_count == 0 for c in verdict.checks_run)
        assert all(c.duration_ms >= 0 for c in verdict.checks_run)
        assert verdict.summary == 'All 5 checks passed with no issues.'
        assert verdict.iteration_number == 4
        parsed = datetime.fromisoformat(verdict.timestamp)
        assert parsed.tzinfo is not None

    def test_tsc_errors_fail_the_verdict_and_become_typescript_issues(self, checks):
        checks['tsc'].return_value = {
            'success': False,
            'errors': [
                {'file': 'src/App.tsx', 'line': 5, 'message': "TS2305: no export 'Foo'"},
                {'file': 'src/Nav.tsx', 'line': None, 'message': 'TS1005: expected ;'},
            ],
        }
        verdict = run_code_validation(_params())

        assert verdict.status == 'fail'
        assert verdict.issues == [
            CriticIssue('src/App.tsx', 5, 'error', 'typescript', "TS2305: no export 'Foo'", None),
            CriticIssue('src/Nav.tsx', None, 'error', 'typescript', 'TS1005: expected ;', None),
        ]
        tsc = verdict.checks_run[0]
        assert (tsc.check, tsc.passed, tsc.issue_count) == ('tsc', False, 2)
        assert all(c.passed for c in verdict.checks_run[1:])
        assert verdict.summary == '4/5 checks passed. 2 errors.'

    def test_warning_only_failure_keeps_status_pass(self, checks):
        # A stub handler is a warning, not an error: it is reported but must
        # not block the build.
        checks['stubs'].return_value = [
            CriticIssue('src/App.tsx', 9, 'warning', 'stub-handler', 'empty onClick'),
        ]
        verdict = run_code_validation(_params())

        assert verdict.status == 'pass'
        assert len(verdict.issues) == 1
        assert verdict.issues[0].severity == 'warning'
        stub = verdict.checks_run[4]
        assert (stub.check, stub.passed, stub.issue_count) == ('stub-handlers', False, 1)
        assert verdict.summary == '4/5 checks passed. 1 warning.'

    def test_single_non_tsc_error_fails_the_verdict(self, checks):
        checks['ie'].return_value = [
            CriticIssue('src/App.tsx', 1, 'error', 'import-export', "no export 'Foo'"),
        ]
        verdict = run_code_validation(_params())

        assert verdict.status == 'fail'
        assert [c.passed for c in verdict.checks_run] == [True, False, True, True, True]
        assert verdict.checks_run[1].issue_count == 1

    def test_several_failing_checks_aggregate_and_dedupe(self, checks):
        same_msg = "TS2305: no export 'Foo'"
        checks['tsc'].return_value = {
            'success': False,
            'errors': [{'file': 'src/App.tsx', 'line': 5, 'message': same_msg}],
        }
        # The import check reports the same error tsc did: must collapse to
        # one, keeping the more specific (import-export) category.
        checks['ie'].return_value = [
            CriticIssue('src/App.tsx', 5, 'error', 'import-export', same_msg),
        ]
        checks['routes'].return_value = [
            CriticIssue('src/routes/index.ts', 3, 'error', 'route', 'duplicate path /home'),
        ]
        checks['mock_data'].return_value = [
            CriticIssue('src/mockData.ts', 12, 'warning', 'mock-data', 'missing field id'),
        ]
        verdict = run_code_validation(_params())

        assert verdict.status == 'fail'
        assert [(i.file, i.line, i.severity, i.category) for i in verdict.issues] == [
            ('src/App.tsx', 5, 'error', 'import-export'),
            ('src/routes/index.ts', 3, 'error', 'route'),
            ('src/mockData.ts', 12, 'warning', 'mock-data'),
        ]
        # issue_count is per-check and pre-dedupe: both tsc and import-export report 1.
        assert [(c.check, c.passed, c.issue_count) for c in verdict.checks_run] == [
            ('tsc', False, 1), ('import-export', False, 1),
            ('routes', False, 1), ('mock-data', False, 1), ('stub-handlers', True, 0),
        ]
        assert verdict.summary == '1/5 checks passed. 2 errors. 1 warning.'

    def test_tsc_failure_without_parsed_errors_is_incomplete(self, checks):
        # tsc exited non-zero but nothing matched the diagnostic regex.
        checks['tsc'].return_value = {'success': False, 'errors': []}
        verdict = run_code_validation(_params())

        assert verdict.checks_run[0].passed is False
        assert verdict.checks_run[0].issue_count == 0
        # No error issue was produced, so the aggregate does not fail (there
        # is nothing to repair), but the check reached no result: not a pass.
        assert verdict.status == 'incomplete'
        assert verdict.checks_run[0].not_checked == 'the TypeScript check reached no result'
        assert verdict.summary == '4/5 checks passed.'

    def test_tsc_not_checked_is_incomplete_with_no_issue(self, checks):
        # No compiler installed: not a pass, and nothing for Kiro to "fix".
        reason = "the project's TypeScript compiler was not found"
        checks['tsc'].return_value = {'success': False, 'checked': False, 'errors': [],
                                      'reason': reason}
        verdict = run_code_validation(_params())

        assert (verdict.checks_run[0].check, verdict.checks_run[0].passed) == ('tsc', False)
        assert verdict.checks_run[0].not_checked == reason
        assert all(c.not_checked is None for c in verdict.checks_run[1:])
        assert verdict.status == 'incomplete'
        assert verdict.issues == []
        assert verdict.summary == '4/5 checks passed.'

    def test_warnings_do_not_turn_an_unchecked_tsc_into_a_pass(self, checks):
        checks['tsc'].return_value = {'success': False, 'checked': False, 'errors': [],
                                      'reason': "the project's TypeScript compiler was not found"}
        checks['stubs'].return_value = [
            CriticIssue('src/App.tsx', 9, 'warning', 'stub-handler', 'empty onClick'),
        ]
        verdict = run_code_validation(_params())

        assert verdict.status == 'incomplete'
        assert [i.severity for i in verdict.issues] == ['warning']

    def test_errors_elsewhere_still_fail_when_tsc_is_not_checked(self, checks):
        # An unavailable compiler hides nothing else: a real error still
        # needs repair, and only that error reaches the fix prompt.
        checks['tsc'].return_value = {'success': False, 'checked': False, 'errors': [],
                                      'reason': "the project's TypeScript compiler was not found"}
        checks['ie'].return_value = [
            CriticIssue('src/App.tsx', 1, 'error', 'import-export', "no export 'Foo'"),
        ]
        verdict = run_code_validation(_params())

        assert verdict.status == 'fail'
        assert [i.category for i in verdict.issues] == ['import-export']


class TestRunCodeValidationDispatch:
    def test_tsc_receives_project_path_and_scope(self, checks):
        run_code_validation(_params(project_path='/p/x', build_scope='ui-only'))
        checks['tsc'].assert_called_once_with('/p/x', 'ui-only')

    def test_import_export_gets_every_modified_file(self, checks):
        run_code_validation(_params(project_path='/p'))
        checks['ie'].assert_called_once_with(ALL_KINDS_OF_FILES, '/p')

    def test_route_check_gets_only_route_like_files(self, checks):
        run_code_validation(_params(project_path='/p'))
        checks['routes'].assert_called_once_with(['src/App.tsx', 'src/routes/index.ts'], '/p')

    def test_mock_data_check_gets_only_data_like_files(self, checks):
        run_code_validation(_params(project_path='/p'))
        checks['mock_data'].assert_called_once_with(['src/mockData.ts', 'src/fixtures.json'], '/p')

    def test_stub_check_gets_only_ts_and_tsx_files(self, checks):
        run_code_validation(_params(project_path='/p'))
        checks['stubs'].assert_called_once_with(
            ['src/App.tsx', 'src/routes/index.ts', 'src/mockData.ts'], '/p',
        )

    def test_filtered_checks_skipped_and_pass_when_nothing_matches(self, checks):
        verdict = run_code_validation(_params(files=['README.md', 'public/logo.svg']))

        checks['routes'].assert_not_called()
        checks['mock_data'].assert_not_called()
        checks['stubs'].assert_not_called()
        # tsc and import-export always run; the skipped checks count as passed.
        checks['tsc'].assert_called_once()
        checks['ie'].assert_called_once()
        assert all(c.passed for c in verdict.checks_run)
        assert len(verdict.checks_run) == 5


class TestRunCodeValidationCheckCrash:
    @pytest.mark.parametrize('crashing, index', [
        ('tsc', 0), ('ie', 1), ('routes', 2), ('mock_data', 3), ('stubs', 4),
    ])
    def test_crashing_check_is_recorded_failed_and_others_still_run(self, checks, crashing, index):
        checks[crashing].side_effect = RuntimeError('subprocess exploded')
        checks['stubs'].return_value = [] if crashing == 'stubs' else [
            CriticIssue('src/App.tsx', 1, 'warning', 'stub-handler', 'empty handler'),
        ]

        verdict = run_code_validation(_params())

        assert len(verdict.checks_run) == 5
        crashed = verdict.checks_run[index]
        assert crashed.check == CHECK_NAMES[index]
        assert crashed.passed is False
        assert crashed.issue_count == 0
        # A crash found no error to repair, but it is not a pass either.
        assert crashed.not_checked == f'the {CHECK_NAMES[index]} check stopped with an internal error'
        assert verdict.status == 'incomplete'
        # Every other check still executed.
        for name, mock in checks.items():
            if name != crashing:
                assert mock.called, f'{name} did not run after {crashing} crashed'
        if crashing != 'stubs':
            assert any(i.category == 'stub-handler' for i in verdict.issues)

    def test_crash_in_one_check_does_not_hide_errors_from_another(self, checks):
        checks['tsc'].side_effect = OSError('npx missing')
        checks['ie'].return_value = [
            CriticIssue('src/App.tsx', 1, 'error', 'import-export', 'bad import'),
        ]
        verdict = run_code_validation(_params())

        assert verdict.status == 'fail'
        assert [i.category for i in verdict.issues] == ['import-export']

    def test_summary_does_not_claim_all_passed_when_a_check_crashed(self, checks):
        checks['tsc'].side_effect = RuntimeError('subprocess exploded')
        verdict = run_code_validation(_params())

        assert verdict.checks_run[0].passed is False
        assert verdict.summary == '4/5 checks passed.'


# ---------------------------------------------------------------------------
# run_reflection_loop
# ---------------------------------------------------------------------------

DEFAULT_MAX_ITERATIONS = settings_service.BUILTIN_DEFAULTS['reflection']['max_iterations']
CEILING_MAX_ITERATIONS = settings_service.MAX_REFLECTION_ITERATIONS

INITIAL_FILES = ['src/App.tsx', 'src/Nav.tsx']
PROJECT = '/proj/demo'
APP_STATE = object()
SETTINGS = {'model': 'claude-x', 'reflection': {'enabled': True, 'max_iterations': 3}}


def _verdict(n_issues: int, iteration: int = 1) -> CriticVerdict:
    """A verdict with *n_issues* errors; zero issues means status 'pass'."""
    issues = [
        _issue(file=f'src/F{i}.tsx', line=i + 1, message=f'problem {i}')
        for i in range(n_issues)
    ]
    return CriticVerdict(
        status='pass' if n_issues == 0 else 'fail',
        issues=issues,
        summary='s',
        checks_run=[],
        timestamp='t',
        iteration_number=iteration,
    )


def _incomplete_verdict(reason: str = "the project's TypeScript compiler was not found",
                        iteration: int = 1) -> CriticVerdict:
    """No error found, but the tsc check reached no result."""
    return CriticVerdict(
        status='incomplete',
        issues=[],
        summary='4/5 checks passed.',
        checks_run=[CheckResult('tsc', False, 0, 1.0, not_checked=reason),
                    CheckResult('import-export', True, 0, 1.0)],
        timestamp='t',
        iteration_number=iteration,
    )


def _fake_parse(line: str) -> dict | None:
    """Deterministic stand-in for parse_kiro_output.

    ``EDIT:<path>`` -> file_edit with path; ``WRITE:<name>`` -> file_write
    carrying only ``file`` (exercises the path fallback); ``TEXT:<t>`` -> a
    plain text event; anything else -> None (must be dropped, not yielded).
    """
    if line.startswith('EDIT:'):
        return {'type': 'file_edit', 'path': line[5:], 'file': line[5:].split('/')[-1]}
    if line.startswith('WRITE:'):
        return {'type': 'file_write', 'file': line[6:]}
    if line.startswith('TEXT:'):
        return {'type': 'text', 'text': line[5:]}
    return None


def _events(lines: list[str]) -> list[dict]:
    """Decode SSE lines, asserting the wire framing on every one."""
    out = []
    for line in lines:
        assert line.startswith('data: '), line
        assert line.endswith('\n\n'), line
        out.append(json.loads(line[len('data: '):]))
    return out


@pytest.fixture
def loop_env():
    """Patch validation and the Kiro fix pass around run_reflection_loop.

    ``validate.side_effect`` is a list of CriticVerdicts returned in order;
    ``kiro.side_effect`` is a list of line-lists, one per fix pass.
    """
    with (
        patch('code_validator.reflection.run_code_validation') as validate,
        patch('kiro_integration.run_kiro_stream') as kiro,
        patch('kiro_integration.parse_kiro_output', side_effect=_fake_parse),
    ):
        kiro.return_value = []
        yield {'validate': validate, 'kiro': kiro}


def _run(max_iterations=DEFAULT_MAX_ITERATIONS, files=None, model='', settings=SETTINGS, resume_id=None):
    return list(run_reflection_loop(
        project_path=PROJECT,
        build_scope='ui-only',
        modified_files=list(INITIAL_FILES if files is None else files),
        max_iterations=max_iterations,
        app_state=APP_STATE,
        model=model,
        settings=settings,
        resume_id=resume_id,
    ))


class TestReflectionLoopEarlyExit:
    def test_no_modified_files_yields_nothing_and_runs_nothing(self, loop_env):
        assert _run(files=[]) == []
        loop_env['validate'].assert_not_called()
        loop_env['kiro'].assert_not_called()

    def test_passing_validation_ends_after_two_events(self, loop_env):
        loop_env['validate'].side_effect = [_verdict(0)]

        events = _events(_run())

        assert events == [
            {'status': 'reflecting', 'message': 'Validating generated code...'},
            {'status': 'reflecting', 'message': 'Validation passed', 'iteration': 1},
        ]
        loop_env['kiro'].assert_not_called()

    def test_incomplete_validation_ends_without_a_fix_pass(self, loop_env):
        # A missing project compiler is neither a pass nor something to fix:
        # the stream must not say "Validation passed" and no model runs.
        loop_env['validate'].side_effect = [_incomplete_verdict()]

        events = _events(_run())

        assert events == [
            {'status': 'reflecting', 'message': 'Validating generated code...'},
            {'status': 'reflecting',
             'message': "Validation incomplete: the project's TypeScript compiler was not found",
             'iteration': 1},
        ]
        loop_env['kiro'].assert_not_called()
        assert loop_env['validate'].call_count == 1

    def test_every_unfinished_check_is_named(self, loop_env):
        verdict = _incomplete_verdict()
        verdict.checks_run.append(CheckResult(
            'routes', False, 0, 1.0, not_checked='the routes check stopped with an internal error'))
        loop_env['validate'].side_effect = [verdict]

        events = _events(_run())

        assert events[-1]['message'] == (
            "Validation incomplete: the project's TypeScript compiler was not found; "
            'the routes check stopped with an internal error')

    def test_first_validation_receives_initial_files_and_no_previous_verdict(self, loop_env):
        loop_env['validate'].side_effect = [_verdict(0)]

        _run()

        (params,) = [c.args[0] for c in loop_env['validate'].call_args_list]
        assert isinstance(params, CriticParams)
        assert sorted(params.modified_files) == sorted(INITIAL_FILES)
        assert params.project_path == PROJECT
        assert params.build_scope == 'ui-only'
        assert params.iteration == 1
        assert params.previous_verdict is None


class TestReflectionLoopFixRound:
    def test_fail_then_pass_requests_one_fix_and_revalidates(self, loop_env):
        first = _verdict(2)
        loop_env['validate'].side_effect = [first, _verdict(0, iteration=2)]
        loop_env['kiro'].side_effect = [['TEXT:working', 'EDIT:src/F0.tsx']]

        events = _events(_run())

        assert events == [
            {'status': 'reflecting', 'message': 'Validating generated code...'},
            {
                'status': 'reflecting',
                'message': f'Found 2 issues, fixing (attempt 1 of {DEFAULT_MAX_ITERATIONS})...',
                'iteration': 1, 'totalIssues': 2,
            },
            {'type': 'text', 'text': 'working'},
            {'type': 'file_edit', 'path': 'src/F0.tsx', 'file': 'F0.tsx'},
            {'status': 'reflecting', 'message': 'Validation passed', 'iteration': 2},
        ]
        assert loop_env['validate'].call_count == 2
        assert loop_env['kiro'].call_count == 1

    def test_fix_then_incomplete_stops_without_another_fix(self, loop_env):
        # The fix pass ran for a real error; once only the unavailable
        # compiler is left, the loop stops and says validation is incomplete.
        loop_env['validate'].side_effect = [_verdict(1), _incomplete_verdict(iteration=2)]
        loop_env['kiro'].side_effect = [[]]

        events = _events(_run())

        assert loop_env['kiro'].call_count == 1
        assert events[-1] == {
            'status': 'reflecting',
            'message': "Validation incomplete: the project's TypeScript compiler was not found",
            'iteration': 2,
        }
        assert not any(e.get('message') == 'Validation passed' for e in events)

    def test_fix_pass_continues_the_projects_conversation(self, loop_env):
        # The fix pass continues the project's own conversation by id; a bare
        # --resume would continue whatever conversation ran last in the folder.
        first = _verdict(1)
        loop_env['validate'].side_effect = [first, _verdict(0)]
        settings = {'model': 'm', 'reflection': {'enabled': True, 'max_iterations': 2}}
        sid = 'cfda0d1a-8304-407c-a3c7-a7c014fba37e'

        _run(model='legacy-model', settings=settings, resume_id=sid)

        (call,) = loop_env['kiro'].call_args_list
        prompt, project_path, app_state = call.args
        assert prompt == build_fix_prompt(verdict_to_dict(first), 1)
        assert '## src/F0.tsx' in prompt and '(line 1) problem 0' in prompt
        assert project_path == PROJECT
        assert app_state is APP_STATE
        assert call.kwargs == {'resume_id': sid, 'model': 'legacy-model', 'settings': settings}

    def test_revalidation_sees_only_files_touched_by_the_fix(self, loop_env):
        first = _verdict(1)
        loop_env['validate'].side_effect = [first, _verdict(0)]
        loop_env['kiro'].side_effect = [[
            'EDIT:src/Fixed.tsx',
            'WRITE:New.tsx',          # no 'path' key: falls back to 'file'
            'EDIT:src/Fixed.tsx',     # duplicate must collapse
            'TEXT:done',              # not a file event: not tracked
            'noise that parses to None',
        ]]

        _run()

        second = loop_env['validate'].call_args_list[1].args[0]
        assert sorted(second.modified_files) == ['New.tsx', 'src/Fixed.tsx']
        assert second.iteration == 2
        assert second.previous_verdict == verdict_to_dict(first)

    def test_unparseable_kiro_lines_are_not_forwarded(self, loop_env):
        loop_env['validate'].side_effect = [_verdict(1), _verdict(0)]
        loop_env['kiro'].side_effect = [['garbage', 'TEXT:kept', '']]

        events = _events(_run())

        forwarded = [e for e in events if e.get('type')]
        assert forwarded == [{'type': 'text', 'text': 'kept'}]

    def test_second_fix_prompt_carries_the_attempt_number(self, loop_env):
        loop_env['validate'].side_effect = [_verdict(2), _verdict(2), _verdict(0)]
        loop_env['kiro'].side_effect = [[], []]

        _events(_run())

        prompts = [c.args[0] for c in loop_env['kiro'].call_args_list]
        assert 'fix attempt' not in prompts[0]
        assert 'This is fix attempt 2.' in prompts[1]


class TestReflectionLoopTermination:
    @pytest.mark.parametrize('max_iterations', [1, DEFAULT_MAX_ITERATIONS, CEILING_MAX_ITERATIONS])
    def test_persistent_failure_stops_after_max_fix_attempts(self, loop_env, max_iterations):
        # Same three issues every time: never passes, never regresses.
        loop_env['validate'].side_effect = [_verdict(3, iteration=i) for i in range(1, max_iterations + 2)]
        loop_env['kiro'].side_effect = [[] for _ in range(max_iterations)]

        events = _events(_run(max_iterations=max_iterations))

        # One validation more than there are fix attempts; one Kiro run per attempt.
        assert loop_env['validate'].call_count == max_iterations + 1
        assert loop_env['kiro'].call_count == max_iterations
        assert events[-1] == {
            'status': 'reflecting',
            'message': f'3 issues remain after {max_iterations} fix attempts, proceeding',
            'iteration': max_iterations + 1,
            'totalIssues': 3,
        }
        fixing = [e for e in events if e['message'].startswith('Found')]
        assert [e['message'] for e in fixing] == [
            f'Found 3 issues, fixing (attempt {i} of {max_iterations})...'
            for i in range(1, max_iterations + 1)
        ]

    def test_zero_max_iterations_validates_once_and_never_calls_kiro(self, loop_env):
        loop_env['validate'].side_effect = [_verdict(2)]

        events = _events(_run(max_iterations=0))

        loop_env['kiro'].assert_not_called()
        assert events[-1]['message'] == '2 issues remain after 0 fix attempts, proceeding'

    def test_fix_that_adds_issues_stops_the_loop(self, loop_env):
        loop_env['validate'].side_effect = [_verdict(2), _verdict(3)]
        loop_env['kiro'].side_effect = [[]]

        events = _events(_run())

        assert loop_env['kiro'].call_count == 1
        assert loop_env['validate'].call_count == 2
        assert events[-1] == {
            'status': 'reflecting',
            'message': 'Fix attempt introduced new issues, proceeding with best result',
            'iteration': 2,
            'totalIssues': 3,
        }

    def test_fix_that_holds_issue_count_steady_keeps_going(self, loop_env):
        # Equal is not "more": the loop must try again rather than stop.
        loop_env['validate'].side_effect = [_verdict(2), _verdict(2), _verdict(0)]
        loop_env['kiro'].side_effect = [[], []]

        events = _events(_run())

        assert loop_env['kiro'].call_count == 2
        assert events[-1]['message'] == 'Validation passed'
        assert not any('introduced new issues' in e['message'] for e in events)

    def test_fix_that_reduces_issues_keeps_going(self, loop_env):
        loop_env['validate'].side_effect = [_verdict(4), _verdict(1), _verdict(0)]
        loop_env['kiro'].side_effect = [[], []]

        events = _events(_run())

        messages = [e['message'] for e in events]
        assert messages == [
            'Validating generated code...',
            f'Found 4 issues, fixing (attempt 1 of {DEFAULT_MAX_ITERATIONS})...',
            f'Found 1 issues, fixing (attempt 2 of {DEFAULT_MAX_ITERATIONS})...',
            'Validation passed',
        ]
        assert events[-1]['iteration'] == 3

    def test_exhaustion_wins_over_regression_on_the_final_iteration(self, loop_env):
        # Last validation shows more issues than before, but the fix budget is
        # spent: the exhaustion message is the one the client sees.
        loop_env['validate'].side_effect = [_verdict(1), _verdict(5)]
        loop_env['kiro'].side_effect = [[]]

        events = _events(_run(max_iterations=1))

        assert events[-1]['message'] == '5 issues remain after 1 fix attempts, proceeding'


class TestReflectionLoopErrors:
    def test_validation_crash_degrades_gracefully(self, loop_env):
        loop_env['validate'].side_effect = RuntimeError('validator exploded')

        events = _events(_run())

        assert events == [
            {'status': 'reflecting', 'message': 'Validating generated code...'},
            {'status': 'reflecting', 'message': 'Validation encountered an error, proceeding'},
        ]
        loop_env['kiro'].assert_not_called()

    def test_kiro_crash_mid_fix_keeps_earlier_events_and_degrades(self, loop_env):
        loop_env['validate'].side_effect = [_verdict(1)]

        def exploding_stream(*args, **kwargs):
            yield 'TEXT:started'
            raise OSError('kiro-cli died')

        loop_env['kiro'].side_effect = exploding_stream

        events = _events(_run())

        assert [e.get('message', e.get('text')) for e in events] == [
            'Validating generated code...',
            f'Found 1 issues, fixing (attempt 1 of {DEFAULT_MAX_ITERATIONS})...',
            'started',
            'Validation encountered an error, proceeding',
        ]
        # The crash ends the loop: no re-validation after the failed fix.
        assert loop_env['validate'].call_count == 1
