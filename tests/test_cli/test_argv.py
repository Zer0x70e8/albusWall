# test_argv: the argument parser (argv / command line → {"cmd","args","kwargs"}).

"""``cli.argv`` 的标准只有两条，用例就按这两条分：

* **切词** = ``shlex``（POSIX）——去引号、转义、空引号、引号不闭合报错；
* **取值** = ``ast.literal_eval``——``3`` / ``1.5`` / ``True`` / ``None`` /
  ``[1, 2]`` / ``{"k": 1}``，不是字面量的词保留成字符串。

再加选项规则：``--k=v``、``--k a b``（0/1/多）、``-x``、``--``、负数、重复合并，
以及列表 ``[...]``（可跨词；能当 Python 列表字面量读就照读，否则按逗号/空白切元素）。
最后钉住「结果能直接序列化成 JSON」——这是 phase 4 直接打它的前提。
"""

from __future__ import annotations

import json

import pytest

from albuswall.cli.argv import (
    ArgvError,
    dumps,
    literal,
    params,
    parse_argv,
    parse_command_line,
    tokenize,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


# ---------------------------------------------------------------------------
# 用户给的样例：一个字不差
# ---------------------------------------------------------------------------

def test_the_documented_example():
    parsed = parse_command_line('cmd a "b" 3 -e --f --g=True --h True')
    assert parsed == {
        "cmd": "cmd",
        "args": ["a", "b", 3],
        "kwargs": {"e": True, "f": True, "g": True, "h": True},
    }


def test_params_slices_out_the_command_payload():
    parsed = parse_command_line("cmd a --x=1")
    assert params(parsed) == {"args": ["a"], "kwargs": {"x": 1}}
    assert params({"cmd": None}) == {"args": [], "kwargs": {}}


def test_result_is_json_serializable():
    parsed = parse_command_line(
        'cmd a 1 1.5 True None [1, 2] {"k": 1} -e --g=False'
    )
    assert json.loads(json.dumps(parsed)) == parsed
    assert json.loads(dumps(parsed)) == parsed


# ---------------------------------------------------------------------------
# 切词：shlex（POSIX）
# ---------------------------------------------------------------------------

def test_tokenize_strips_quotes_and_keeps_words():
    assert tokenize('cmd a "b c" d') == ["cmd", "a", "b c", "d"]


def test_tokenize_supports_escapes_and_empty_words():
    assert tokenize(r"a\ b '' c") == ["a b", "", "c"]


def test_tokenize_unterminated_quote_raises():
    with pytest.raises(ArgvError):
        tokenize('cmd "oops')


def test_argv_error_is_a_value_error():
    assert issubclass(ArgvError, ValueError)


# ---------------------------------------------------------------------------
# 取值：Python 字面量
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("1", 1),
        ("-2", -2),
        ("1.5", 1.5),
        ("1e-3", 0.001),
        ("True", True),
        ("False", False),
        ("None", None),
        ("[1, 2]", [1, 2]),
        ("{'k': 1}", {"k": 1}),
        ("'x'", "x"),
        ("a", "a"),
        ("false", "false"),          # Python 没有小写字面量
        ("", ""),
    ],
)
def test_literal(word: str, expected):
    assert literal(word) == expected


# ---------------------------------------------------------------------------
# 结构：cmd / args / kwargs
# ---------------------------------------------------------------------------

def test_first_word_is_the_command_and_is_not_evaluated():
    assert parse_argv(["42", "x"]) == {"cmd": "42", "args": ["x"], "kwargs": {}}


def test_empty_input_has_no_command():
    assert parse_command_line("") == {"cmd": None, "args": [], "kwargs": {}}


def test_positional_arguments_are_literals():
    assert parse_argv(["cmd", "a", "3", "True"])["args"] == ["a", 3, True]


# ---------------------------------------------------------------------------
# 列表
# ---------------------------------------------------------------------------

def test_the_list_example():
    parsed = parse_command_line('cmd --l1 a 2 --l2 [e, "d"] --l3=[6]')
    assert parsed["kwargs"] == {
        "l1": ["a", 2],
        "l2": ["e", "d"],
        "l3": [6],
    }


def test_list_is_a_python_literal_when_it_can_be_read():
    parsed = parse_command_line("cmd --k [1, 2] --j [[1], [2]] --h [e]")
    assert parsed["kwargs"] == {"k": [1, 2], "j": [[1], [2]], "h": ["e"]}


def test_empty_list():
    assert parse_command_line("cmd --k []")["kwargs"] == {"k": []}


def test_bare_words_in_a_list_become_strings():
    assert parse_command_line("cmd --k [a, b]")["kwargs"] == {"k": ["a", "b"]}


def test_list_elements_are_literals():
    parsed = parse_command_line("cmd --k [1, 1.5, True, None, a]")
    assert parsed["kwargs"] == {"k": [1, 1.5, True, None, "a"]}


def test_list_survives_commas_and_spaces():
    assert parse_command_line("cmd --k [a b]")["kwargs"] == {"k": ["a", "b"]}


def test_list_with_a_trailing_comma():
    assert parse_command_line("cmd --k [1, 2, ]")["kwargs"] == {"k": [1, 2]}


def test_inline_list_after_equals():
    assert parse_command_line("cmd --k=[1, 2]")["kwargs"] == {"k": [1, 2]}
    assert parse_command_line("cmd --k=[a, b]")["kwargs"] == {"k": ["a", "b"]}


def test_quoted_list_literal_keeps_inner_commas():
    parsed = parse_command_line('cmd --k=\'["a,b", "c"]\'')
    assert parsed["kwargs"] == {"k": ["a,b", "c"]}


def test_list_as_a_positional_argument():
    assert parse_command_line("cmd [1, 2] [a]")["args"] == [[1, 2], ["a"]]


def test_list_after_double_dash():
    assert parse_command_line("cmd -- [1, 2]")["args"] == [[1, 2]]


def test_unterminated_list_raises():
    with pytest.raises(ArgvError):
        parse_command_line("cmd --k [a, b")
    with pytest.raises(ArgvError):
        parse_command_line("cmd --k=[a, b")


def test_list_values_stop_at_the_next_option():
    parsed = parse_command_line("cmd --k [a, b] --j 1")
    assert parsed["kwargs"] == {"k": ["a", "b"], "j": 1}


# ---------------------------------------------------------------------------
# 选项
# ---------------------------------------------------------------------------

def test_option_with_equals_takes_one_word():
    assert parse_command_line("cmd --k=1")["kwargs"] == {"k": 1}
    assert parse_command_line("cmd --k=a")["kwargs"] == {"k": "a"}


def test_bare_option_is_true():
    assert parse_command_line("cmd --flag -x")["kwargs"] == {
        "flag": True, "x": True,
    }


def test_option_takes_one_following_word():
    assert parse_command_line("cmd --k 1")["kwargs"] == {"k": 1}


def test_option_takes_several_following_words_as_a_list():
    assert parse_command_line("cmd --k 1 a 2")["kwargs"] == {"k": [1, "a", 2]}


def test_option_stops_at_the_next_option():
    parsed = parse_command_line("cmd --k 1 2 --j True")
    assert parsed["kwargs"] == {"k": [1, 2], "j": True}


def test_repeated_option_merges_in_order():
    assert parse_command_line("cmd --k 1 --k 2")["kwargs"] == {"k": [1, 2]}
    assert parse_command_line("cmd --k 1 2 --k 3")["kwargs"] == {"k": [1, 2, 3]}


def test_double_dash_turns_the_rest_into_positionals():
    parsed = parse_command_line("cmd --k 1 -- --not-an-option -2")
    assert parsed["kwargs"] == {"k": 1}
    assert parsed["args"] == ["--not-an-option", -2]


def test_negative_numbers_are_values_not_options():
    assert parse_command_line("cmd -1 -2.5")["args"] == [-1, -2.5]
    assert parse_command_line("cmd --k -1")["kwargs"] == {"k": -1}


def test_empty_option_name_raises():
    with pytest.raises(ArgvError):
        parse_command_line("cmd --=1")


def test_single_dash_is_a_positional():
    assert parse_command_line("cmd -")["args"] == ["-"]
