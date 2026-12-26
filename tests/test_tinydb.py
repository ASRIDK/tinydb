"""End-to-end tests that drive the tinydb REPL through stdin."""

import os
import random
import subprocess
import tempfile
import unittest
from pathlib import Path

BINARY = Path(__file__).resolve().parent.parent / "build" / "tinydb"


def parse_tree(lines):
    """Parses `.btree` output into nested dicts: {"type", "keys", "children"}."""
    root = None
    stack = []  # (depth, node)
    for line in lines:
        stripped = line.lstrip(" ")
        depth = (len(line) - len(stripped)) // 2
        text = stripped.removeprefix("- ")
        while stack and stack[-1][0] >= depth:
            stack.pop()
        parent = stack[-1][1] if stack else None
        if text.startswith(("internal", "leaf")):
            node = {"type": text.split()[0], "keys": [], "children": []}
            if parent is None:
                root = node
            else:
                parent["children"].append(node)
            stack.append((depth, node))
        elif text.startswith("key "):
            parent["keys"].append(int(text[4:]))
        else:
            parent["keys"].append(int(text))
    return root


def check_btree(node, depth=0, leaf_depths=None):
    """Asserts B-tree invariants and returns (min_key, max_key) of the subtree."""
    if leaf_depths is None:
        leaf_depths = set()
    keys = node["keys"]
    assert keys == sorted(keys) and len(set(keys)) == len(keys), f"unsorted keys {keys}"
    if node["type"] == "leaf":
        leaf_depths.add(depth)
        assert len(leaf_depths) == 1, "leaves at different depths"
        return keys[0], keys[-1]

    assert len(node["children"]) == len(keys) + 1, "child/key count mismatch"
    lowest = highest = None
    for i, child in enumerate(node["children"]):
        low, high = check_btree(child, depth + 1, leaf_depths)
        if i < len(keys):
            assert high == keys[i], f"separator {keys[i]} != child max {high}"
        if i > 0:
            assert low > keys[i - 1], "child overlaps left sibling"
        lowest = low if lowest is None else lowest
        highest = high
    return lowest, highest


class TestTinyDB(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        os.remove(self.db_path)

    def tearDown(self):
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def run_script(self, commands):
        """Feeds `commands` to a fresh process and returns its stdout split into lines."""
        script = "\n".join(commands) + "\n"
        result = subprocess.run(
            [str(BINARY), self.db_path], input=script, capture_output=True, text=True, timeout=30
        )
        return result.stdout.split("\n")

    def run_raw(self, commands):
        """Like run_script but returns the full CompletedProcess (return code, stderr)."""
        script = "\n".join(commands) + "\n"
        return subprocess.run(
            [str(BINARY), self.db_path], input=script, capture_output=True, text=True, timeout=30
        )

    def test_end_of_input_without_exit_is_a_clean_shutdown(self):
        result = self.run_raw(["insert 1 a b"])  # no .exit: stdin just ends
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        self.assertIn("db > Executed.", result.stdout)

    def test_end_of_input_persists_data(self):
        self.run_raw(["insert 1 a b"])
        output = self.run_script(["select", ".exit"])
        self.assertEqual(output[0], "db > (1, a, b)")

    def test_inserts_and_retrieves_a_row(self):
        output = self.run_script(["insert 1 user1 person1@example.com", "select", ".exit"])
        self.assertEqual(
            output,
            ["db > Executed.", "db > (1, user1, person1@example.com)", "Executed.", "db > "],
        )

    def test_keeps_data_after_closing_connection(self):
        output = self.run_script(["insert 1 user1 person1@example.com", ".exit"])
        self.assertEqual(output, ["db > Executed.", "db > "])
        output = self.run_script(["select", ".exit"])
        self.assertEqual(output, ["db > (1, user1, person1@example.com)", "Executed.", "db > "])

    def test_rejects_duplicate_id(self):
        output = self.run_script(
            [
                "insert 1 user1 person1@example.com",
                "insert 1 user1 person1@example.com",
                "select",
                ".exit",
            ]
        )
        self.assertEqual(
            output,
            [
                "db > Executed.",
                "db > Error: Duplicate key.",
                "db > (1, user1, person1@example.com)",
                "Executed.",
                "db > ",
            ],
        )

    def test_prints_constants(self):
        output = self.run_script([".constants", ".exit"])
        self.assertEqual(
            output,
            [
                "db > Constants:",
                "ROW_SIZE: 293",
                "COMMON_NODE_HEADER_SIZE: 6",
                "LEAF_NODE_HEADER_SIZE: 14",
                "LEAF_NODE_CELL_SIZE: 297",
                "LEAF_NODE_SPACE_FOR_CELLS: 4082",
                "LEAF_NODE_MAX_CELLS: 13",
                "db > ",
            ],
        )

    def test_prints_structure_of_one_node_btree(self):
        commands = [f"insert {i} user{i} person{i}@example.com" for i in (3, 1, 2)]
        commands += [".btree", ".exit"]
        output = self.run_script(commands)
        self.assertEqual(
            output,
            [
                "db > Executed.",
                "db > Executed.",
                "db > Executed.",
                "db > Tree:",
                "- leaf (size 3)",
                "  - 1",
                "  - 2",
                "  - 3",
                "db > ",
            ],
        )

    def test_allows_strings_of_maximum_length(self):
        username = "a" * 32
        email = "a" * 255
        output = self.run_script([f"insert 1 {username} {email}", "select", ".exit"])
        self.assertEqual(
            output, ["db > Executed.", f"db > (1, {username}, {email})", "Executed.", "db > "]
        )

    def test_rejects_strings_that_are_too_long(self):
        username = "a" * 33
        email = "a" * 256
        output = self.run_script([f"insert 1 {username} {email}", "select", ".exit"])
        self.assertEqual(output, ["db > String is too long.", "db > Executed.", "db > "])

    def test_rejects_negative_id(self):
        output = self.run_script(["insert -1 cstack foo@bar.com", "select", ".exit"])
        self.assertEqual(output, ["db > ID must be positive.", "db > Executed.", "db > "])

    def test_rejects_insert_keyword_with_trailing_characters(self):
        output = self.run_script(["insertx 1 user1 a@b.com", "select", ".exit"])
        self.assertEqual(
            output,
            [
                "db > Unrecognized keyword at start of 'insertx 1 user1 a@b.com'.",
                "db > Executed.",
                "db > ",
            ],
        )

    def test_rejects_id_larger_than_uint32(self):
        output = self.run_script(["insert 4294967296 user1 a@b.com", "select", ".exit"])
        self.assertEqual(
            output,
            ["db > Syntax error. Could not parse statement.", "db > Executed.", "db > "],
        )

    def test_accepts_boundary_ids(self):
        output = self.run_script(["insert 0 a a@b.c", "insert 4294967295 z z@b.c", "select", ".exit"])
        self.assertEqual(
            output,
            [
                "db > Executed.",
                "db > Executed.",
                "db > (0, a, a@b.c)",
                "(4294967295, z, z@b.c)",
                "Executed.",
                "db > ",
            ],
        )

    def test_rejects_ids_that_overflow_long(self):
        output = self.run_script(
            ["insert 99999999999999999999 a b", "insert -99999999999999999999 a b", ".exit"]
        )
        self.assertEqual(
            output,
            [
                "db > Syntax error. Could not parse statement.",
                "db > ID must be positive.",
                "db > ",
            ],
        )

    def test_bare_insert_is_a_syntax_error(self):
        output = self.run_script(["insert", ".exit"])
        self.assertEqual(output, ["db > Syntax error. Could not parse statement.", "db > "])

    def test_select_with_non_integer_argument_is_a_syntax_error(self):
        output = self.run_script(["select extra", "select 1 2 3", ".exit"])
        self.assertEqual(output[:2], ["db > Syntax error. Could not parse statement."] * 2)

    def test_select_keyword_with_trailing_characters_is_unrecognized(self):
        output = self.run_script(["selectx", ".exit"])
        self.assertEqual(output, ["db > Unrecognized keyword at start of 'selectx'.", "db > "])

    def test_head_prints_first_rows_in_key_order(self):
        inserts = [f"insert {i} u{i} u{i}@x" for i in (5, 1, 9, 3, 7)]
        output = self.run_script(inserts + ["head 3", "head 0", "head 99", ".exit"])
        self.assertEqual(
            output[5:9],
            ["db > (1, u1, u1@x)", "(3, u3, u3@x)", "(5, u5, u5@x)", "Executed."],
        )
        self.assertEqual(output[9], "db > Executed.")
        self.assertEqual(len([line for line in output[10:] if "(" in line]), 5)

    def test_head_across_leaves_and_on_empty_table(self):
        self.assertEqual(self.run_script(["head 2", ".exit"])[0], "db > Executed.")
        inserts = [f"insert {i} u{i} u{i}@x" for i in range(1, 41)]
        output = self.run_script(inserts + ["head 25", ".exit"])
        rows = [line.replace("db > ", "") for line in output[40:] if "(" in line]
        self.assertEqual(rows, [f"({i}, u{i}, u{i}@x)" for i in range(1, 26)])

    def test_head_rejects_bad_arguments(self):
        output = self.run_script(["head", "head -1", "head x", "head 1 2", "headx 1", ".exit"])
        self.assertEqual(output[0], "db > Syntax error. Could not parse statement.")
        self.assertEqual(output[1], "db > ID must be positive.")
        self.assertEqual(output[2], "db > Syntax error. Could not parse statement.")
        self.assertEqual(output[3], "db > Syntax error. Could not parse statement.")
        self.assertIn("Unrecognized", output[4])

    def test_tail_prints_last_rows_in_key_order(self):
        inserts = [f"insert {i} u{i} u{i}@x" for i in (5, 1, 9, 3, 7)]
        output = self.run_script(inserts + ["tail 2", "tail 0", "tail 99", ".exit"])
        self.assertEqual(
            output[5:8],
            ["db > (7, u7, u7@x)", "(9, u9, u9@x)", "Executed."],
        )
        self.assertEqual(output[8], "db > Executed.")
        self.assertEqual(len([line for line in output[9:] if "(" in line]), 5)

    def test_tail_across_leaves_and_on_empty_table(self):
        self.assertEqual(self.run_script(["tail 2", ".exit"])[0], "db > Executed.")
        inserts = [f"insert {i} u{i} u{i}@x" for i in range(1, 41)]
        output = self.run_script(inserts + ["tail 25", ".exit"])
        rows = [line.replace("db > ", "") for line in output[40:] if "(" in line]
        self.assertEqual(rows, [f"({i}, u{i}, u{i}@x)" for i in range(16, 41)])

    def test_tail_rejects_bad_arguments(self):
        output = self.run_script(["tail", "tail -1", "tail x", "tail 1 2", "tailx 1", ".exit"])
        self.assertEqual(output[0], "db > Syntax error. Could not parse statement.")
        self.assertEqual(output[1], "db > ID must be positive.")
        self.assertEqual(output[2], "db > Syntax error. Could not parse statement.")
        self.assertEqual(output[3], "db > Syntax error. Could not parse statement.")
        self.assertIn("Unrecognized", output[4])

    def test_select_by_id_returns_only_that_row(self):
        output = self.run_script(
            ["insert 1 a a@x", "insert 2 b b@x", "insert 3 c c@x", "select 2", ".exit"]
        )
        self.assertEqual(output[3:5], ["db > (2, b, b@x)", "Executed."])

    def test_select_by_id_missing_row_prints_nothing(self):
        output = self.run_script(["insert 1 a a@x", "select 7", "select 0", ".exit"])
        self.assertEqual(output[1:4], ["db > Executed.", "db > Executed.", "db > "])

    def test_select_range_returns_inclusive_ids_in_order(self):
        inserts = [f"insert {i} u{i} u{i}@x" for i in (5, 1, 9, 3, 7)]
        output = self.run_script(inserts + ["select 3 7", "select 4 4", "select 10 20", ".exit"])
        self.assertEqual(output[5:9], ["db > (3, u3, u3@x)", "(5, u5, u5@x)", "(7, u7, u7@x)", "Executed."])
        self.assertEqual(output[9:11], ["db > Executed.", "db > Executed."])

    def test_select_range_on_empty_table_and_across_leaves(self):
        self.assertEqual(self.run_script(["select 1 5", ".exit"])[0:2], ["db > Executed.", "db > "])
        inserts = [f"insert {i} u{i} u{i}@x" for i in range(1, 41)]
        output = self.run_script(inserts + ["select 8 33", ".exit"])
        rows = [line.replace("db > ", "") for line in output[40:] if "(" in line]
        self.assertEqual(rows, [f"({i}, u{i}, u{i}@x)" for i in range(8, 34)])

    def test_select_range_matches_brute_force_on_sparse_ids_across_leaves(self):
        # Sparse ids make range bounds fall into gaps and on leaf boundaries.
        rng = random.Random(7)
        ids = sorted(rng.sample(range(1, 400), 120))
        inserts = [f"insert {i} u{i} u{i}@x" for i in rng.sample(ids, len(ids))]
        bounds = [(0, 0), (0, 1000), (ids[0], ids[0]), (ids[-1], ids[-1] + 50), (ids[-1] + 1, ids[-1] + 9)]
        bounds += [tuple(sorted(rng.sample(range(0, 420), 2))) for _ in range(25)]
        for low, high in bounds:
            with self.subTest(low=low, high=high):
                output = self.run_script(inserts + [f"select {low} {high}", ".exit"])
                rows = [line.replace("db > ", "") for line in output[len(inserts):] if "(" in line]
                expected = [f"({i}, u{i}, u{i}@x)" for i in ids if low <= i <= high]
                self.assertEqual(rows, expected)

    def test_select_range_rejects_reversed_negative_and_extra_arguments(self):
        output = self.run_script(["select 5 2", "select -1 4", "select 1 -4", "select 1 2 3", "select 1 x", ".exit"])
        self.assertEqual(output[0], "db > Syntax error. Could not parse statement.")
        self.assertEqual(output[1], "db > ID must be positive.")
        self.assertEqual(output[2], "db > ID must be positive.")
        self.assertEqual(output[3], "db > Syntax error. Could not parse statement.")
        self.assertEqual(output[4], "db > Syntax error. Could not parse statement.")

    def test_select_by_id_across_a_multi_level_tree(self):
        inserts = [f"insert {i} u{i} u{i}@x" for i in range(1, 41)]
        output = self.run_script(inserts + ["select 1", "select 20", "select 40", "select 41", ".exit"])
        tail = "\n".join(output[40:])
        for expected in ("(1, u1, u1@x)", "(20, u20, u20@x)", "(40, u40, u40@x)"):
            self.assertIn(expected, tail)
        self.assertNotIn("(41,", tail)

    def test_select_by_negative_id_is_rejected(self):
        output = self.run_script(["select -1", ".exit"])
        self.assertEqual(output[0], "db > ID must be positive.")

    def test_rejects_malformed_insert(self):
        output = self.run_script(["insert 1 onlyuser", "insert abc user email", ".exit"])
        self.assertEqual(
            output,
            [
                "db > Syntax error. Could not parse statement.",
                "db > Syntax error. Could not parse statement.",
                "db > ",
            ],
        )

    def test_rejects_insert_with_extra_tokens(self):
        output = self.run_script(["insert 1 user1 a@b.com junk", "select", ".exit"])
        self.assertEqual(
            output,
            ["db > Syntax error. Could not parse statement.", "db > Executed.", "db > "],
        )

    def test_prints_structure_of_three_leaf_node_btree(self):
        commands = [f"insert {i} user{i} person{i}@example.com" for i in range(1, 15)]
        commands += [".btree", "insert 15 user15 person15@example.com", ".exit"]
        output = self.run_script(commands)
        self.assertEqual(
            output[14:],
            [
                "db > Tree:",
                "- internal (size 1)",
                "  - leaf (size 7)",
                *[f"    - {i}" for i in range(1, 8)],
                "  - key 7",
                "  - leaf (size 7)",
                *[f"    - {i}" for i in range(8, 15)],
                "db > Executed.",
                "db > ",
            ],
        )

    def test_prints_all_rows_in_a_multi_level_tree(self):
        commands = [f"insert {i} user{i} person{i}@example.com" for i in range(1, 16)]
        commands += ["select", ".exit"]
        output = self.run_script(commands)
        expected_rows = ["(1, user1, person1@example.com)"]
        expected_rows += [f"({i}, user{i}, person{i}@example.com)" for i in range(2, 16)]
        self.assertEqual(
            output[15:], ["db > " + expected_rows[0], *expected_rows[1:], "Executed.", "db > "]
        )

    def test_returns_rows_sorted_after_random_inserts(self):
        ids = list(range(1, 31))
        random.Random(42).shuffle(ids)
        commands = [f"insert {i} user{i} person{i}@example.com" for i in ids]
        commands += ["select", ".exit"]
        output = self.run_script(commands)
        rows = [line.removeprefix("db > ") for line in output[len(ids) : len(ids) + 30]]
        self.assertEqual(rows, [f"({i}, user{i}, person{i}@example.com)" for i in range(1, 31)])

    def test_prints_structure_of_four_leaf_node_btree(self):
        commands = [f"insert {i} user{i} person{i}@example.com" for i in range(1, 31)]
        commands += [".btree", ".exit"]
        output = self.run_script(commands)
        expected = ["db > Tree:", "- internal (size 3)"]
        for low, high, separator in ((1, 7, 7), (8, 14, 14), (15, 21, 21), (22, 30, None)):
            expected.append(f"  - leaf (size {high - low + 1})")
            expected += [f"    - {i}" for i in range(low, high + 1)]
            if separator is not None:
                expected.append(f"  - key {separator}")
        expected.append("db > ")
        self.assertEqual(output[30:], expected)

    def test_survives_many_random_inserts_and_reopen(self):
        ids = list(range(1, 501))
        random.Random(7).shuffle(ids)
        commands = [f"insert {i} user{i} person{i}@example.com" for i in ids]
        output = self.run_script(commands + [".exit"])
        self.assertEqual(output.count("db > Executed."), 500)
        self.assertNotIn("Error", "\n".join(output))

        output = self.run_script(["select", ".exit"])
        rows = [line.removeprefix("db > ") for line in output[:500]]
        self.assertEqual(rows, [f"({i}, user{i}, person{i}@example.com)" for i in range(1, 501)])

    def test_prints_error_when_table_is_full(self):
        commands = [f"insert {i} user{i} person{i}@example.com" for i in range(1, 2001)]
        output = self.run_script(commands + [".exit"])
        joined = "\n".join(output)
        self.assertIn("Error: Table full.", joined)

        inserted = joined.count("Executed.")
        output = self.run_script(["select", ".exit"])
        self.assertEqual(len(output) - 2, inserted)  # every accepted row is persisted

    def test_ignores_blank_lines(self):
        output = self.run_script(["", "insert 1 a b", "", "select", ".exit"])
        self.assertEqual(output[:3], ["db > db > Executed.", "db > db > (1, a, b)", "Executed."])
        self.assertNotIn("Unrecognized", "\n".join(output))

    def test_accepts_crlf_line_endings(self):
        script = "insert 1 a b\r\nselect\r\n.exit\r\n"
        result = subprocess.run(
            [str(BINARY), self.db_path], input=script, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("db > (1, a, b)", result.stdout)
        self.assertNotIn("Syntax error", result.stdout)

    def test_reports_unrecognized_meta_command_and_keyword(self):
        output = self.run_script([".nope", "frobnicate", ".exit"])
        self.assertEqual(
            output[:2],
            ["db > Unrecognized command '.nope'.", "db > Unrecognized keyword at start of 'frobnicate'."],
        )

    def test_rejects_non_integer_ids(self):
        output = self.run_script(["insert 1.5 a b", "insert 5x a b", "select", ".exit"])
        self.assertEqual(
            output,
            [
                "db > Syntax error. Could not parse statement.",
                "db > Syntax error. Could not parse statement.",
                "db > Executed.",
                "db > ",
            ],
        )

    def test_keywords_are_case_sensitive_and_not_whitespace_trimmed(self):
        output = self.run_script(["INSERT 1 a b", "  insert 1 a b", "select", ".exit"])
        self.assertEqual(
            output,
            [
                "db > Unrecognized keyword at start of 'INSERT 1 a b'.",
                "db > Unrecognized keyword at start of '  insert 1 a b'.",
                "db > Executed.",
                "db > ",
            ],
        )

    def test_meta_command_with_trailing_arguments_is_unrecognized(self):
        output = self.run_script([".exit now", ".exit"])
        self.assertEqual(output, ["db > Unrecognized command '.exit now'.", "db > "])

    def test_accepts_id_zero(self):
        output = self.run_script(["insert 0 zero z@example.com", "select", ".exit"])
        self.assertEqual(output, ["db > Executed.", "db > (0, zero, z@example.com)", "Executed.", "db > "])

    def test_select_on_empty_database_prints_only_executed(self):
        self.assertEqual(self.run_script(["select", ".exit"])[:1], ["db > Executed."])

    def test_unopenable_database_path_fails_with_message(self):
        result = subprocess.run(
            [str(BINARY), "/nonexistent-dir/x.db"], input="", capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("unable to open database file", result.stderr)

    def test_missing_database_argument_prints_usage(self):
        result = subprocess.run([str(BINARY)], input="", capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Usage:", result.stderr)

    def test_file_that_is_not_whole_pages_is_reported_corrupt(self):
        with open(self.db_path, "wb") as f:
            f.write(b"x" * 100)
        result = self.run_raw([".exit"])
        self.assertEqual(result.returncode, 1)
        self.assertIn("Corrupt file", result.stderr)
        with open(self.db_path, "rb") as f:
            self.assertEqual(f.read(), b"x" * 100)  # left untouched

    def test_tree_invariants_hold_after_internal_splits(self):
        for seed in range(5):
            with self.subTest(seed=seed):
                if os.path.exists(self.db_path):
                    os.remove(self.db_path)
                ids = list(range(1, 301))
                random.Random(seed).shuffle(ids)
                commands = [f"insert {i} user{i} person{i}@example.com" for i in ids]
                self.run_script(commands + [".exit"])

                output = self.run_script([".btree", ".exit"])
                tree_lines = [output[0].removeprefix("db > Tree:")] + output[1:-1]
                tree = parse_tree([line for line in tree_lines if line])
                self.assertEqual(tree["type"], "internal")
                self.assertEqual(check_btree(tree), (1, 300))

    def test_count_reports_number_of_rows(self):
        inserts = [f"insert {i} u{i} u{i}@x" for i in range(1, 41)]
        output = self.run_script(["count"] + inserts + ["count", "insert 5 d d@x", "count", ".exit"])
        self.assertEqual(output[:2], ["db > Count: 0", "Executed."])
        self.assertEqual(output[-6:], [
            "db > Count: 40", "Executed.",
            "db > Error: Duplicate key.",
            "db > Count: 40", "Executed.", "db > ",
        ])

    def test_count_persists_and_rejects_arguments(self):
        self.run_script(["insert 1 a a@x", "insert 2 b b@x", ".exit"])
        output = self.run_script(["count", "count now", "counts", ".exit"])
        self.assertEqual(output[:2], ["db > Count: 2", "Executed."])
        self.assertEqual(output[2], "db > Syntax error. Could not parse statement.")
        self.assertEqual(output[3], "db > Unrecognized keyword at start of 'counts'.")

    def test_count_range_counts_inclusive_ids_across_leaves(self):
        ids = list(range(10, 400, 10))  # sparse ids spanning several leaves
        inserts = [f"insert {i} u{i} u{i}@x" for i in ids]
        queries = [(1, 5), (10, 10), (15, 35), (10, 390), (385, 1000), (0, 4294967295), (391, 500)]
        output = self.run_script(inserts + [f"count {lo} {hi}" for lo, hi in queries] + [".exit"])
        got = [line for line in output if line.startswith("db > Count:")]
        expected = [sum(lo <= i <= hi for i in ids) for lo, hi in queries]
        self.assertEqual(got, [f"db > Count: {n}" for n in expected])

    def test_count_range_on_empty_table_and_bad_arguments(self):
        output = self.run_script([
            "count 1 5", "count 5 1", "count 1", "count 1 2 3", "count a b", "count -1 4", ".exit",
        ])
        self.assertEqual(output[:2], ["db > Count: 0", "Executed."])
        self.assertEqual(output[2:6], ["db > Syntax error. Could not parse statement."] * 4)
        self.assertEqual(output[6], "db > ID must be positive.")

    @staticmethod
    def _truth_values(output):
        return [line.replace("db > ", "") for line in output if line.replace("db > ", "") in ("true", "false")]

    def test_exists_reports_presence_of_an_id(self):
        output = self.run_script(["exists 1", "insert 1 a a@x", "insert 7 b b@x", "exists 1", "exists 7", "exists 3", "exists 99", ".exit"])
        self.assertEqual(self._truth_values(output), ["false", "true", "true", "false", "false"])

    def test_exists_across_leaves(self):
        inserts = [f"insert {i} u{i} u{i}@x" for i in range(1, 41)]
        output = self.run_script(inserts + ["exists 1", "exists 20", "exists 40", "exists 41", ".exit"])
        self.assertEqual(self._truth_values(output), ["true", "true", "true", "false"])

    def test_exists_rejects_bad_arguments(self):
        output = self.run_script(["exists", "exists x", "exists 1 2", "exists -1", "existsx 1", ".exit"])
        self.assertEqual(output[:3], ["db > Syntax error. Could not parse statement."] * 3)
        self.assertEqual(output[3], "db > ID must be positive.")
        self.assertEqual(output[4], "db > Unrecognized keyword at start of 'existsx 1'.")

    def test_next_returns_first_row_with_greater_id(self):
        output = self.run_script(["next 1", "insert 2 b b@x", "insert 5 e e@x", "insert 9 i i@x",
                                  "next 0", "next 2", "next 3", "next 5", "next 9", "next 4294967295", ".exit"])
        rows = [line.removeprefix("db > ") for line in output if line.removeprefix("db > ").startswith("(")]
        self.assertEqual(rows, ["(2, b, b@x)", "(5, e, e@x)", "(5, e, e@x)", "(9, i, i@x)"])

    def test_next_crosses_leaf_boundaries(self):
        inserts = [f"insert {i * 2} u{i} u{i}@x" for i in range(1, 41)]
        output = self.run_script(inserts + [f"next {i}" for i in (1, 13, 39, 79, 80)] + [".exit"])
        rows = [line.removeprefix("db > ") for line in output if line.removeprefix("db > ").startswith("(")]
        self.assertEqual(rows, ["(2, u1, u1@x)", "(14, u7, u7@x)", "(40, u20, u20@x)", "(80, u40, u40@x)"])

    def test_next_rejects_bad_arguments(self):
        output = self.run_script(["next", "next x", "next 1 2", "next -1", "nextx 1", ".exit"])
        self.assertEqual(output[:3], ["db > Syntax error. Could not parse statement."] * 3)
        self.assertEqual(output[3], "db > ID must be positive.")
        self.assertEqual(output[4], "db > Unrecognized keyword at start of 'nextx 1'.")

    def test_prev_returns_last_row_with_smaller_id(self):
        output = self.run_script(["prev 5", "insert 2 b b@x", "insert 5 e e@x", "insert 9 i i@x",
                                  "prev 1", "prev 2", "prev 3", "prev 5", "prev 6", "prev 4294967295", ".exit"])
        rows = [line.removeprefix("db > ") for line in output if line.removeprefix("db > ").startswith("(")]
        self.assertEqual(rows, ["(2, b, b@x)", "(2, b, b@x)", "(5, e, e@x)", "(9, i, i@x)"])

    def test_prev_crosses_leaf_boundaries(self):
        inserts = [f"insert {i * 2} u{i} u{i}@x" for i in range(1, 41)]
        output = self.run_script(inserts + [f"prev {i}" for i in (2, 3, 14, 41, 81, 200)] + [".exit"])
        rows = [line.removeprefix("db > ") for line in output if line.removeprefix("db > ").startswith("(")]
        self.assertEqual(rows, ["(2, u1, u1@x)", "(12, u6, u6@x)", "(40, u20, u20@x)",
                                "(80, u40, u40@x)", "(80, u40, u40@x)"])

    def test_prev_rejects_bad_arguments(self):
        output = self.run_script(["prev", "prev x", "prev 1 2", "prev -1", "prevx 1", ".exit"])
        self.assertEqual(output[:3], ["db > Syntax error. Could not parse statement."] * 3)
        self.assertEqual(output[3], "db > ID must be positive.")
        self.assertEqual(output[4], "db > Unrecognized keyword at start of 'prevx 1'.")

    def test_nth_prints_row_at_position_in_key_order(self):
        output = self.run_script(["nth 1", "insert 9 i i@x", "insert 2 b b@x", "insert 5 e e@x",
                                  "nth 1", "nth 2", "nth 3", "nth 4", ".exit"])
        rows = [line.removeprefix("db > ") for line in output if line.startswith("db > (") or line.startswith("(")]
        self.assertEqual(rows, ["(2, b, b@x)", "(5, e, e@x)", "(9, i, i@x)"])

    def test_nth_across_leaves_is_inverse_of_rank(self):
        inserts = [f"insert {i * 2} u{i} u{i}@x" for i in range(1, 61)]
        output = self.run_script(inserts + ["nth 1", "nth 30", "nth 60", "nth 61", "nth 0", ".exit"])
        rows = [line.removeprefix("db > ") for line in output if "(" in line and "u" in line]
        self.assertEqual(rows, ["(2, u1, u1@x)", "(60, u30, u30@x)", "(120, u60, u60@x)"])

    def test_nth_rejects_bad_arguments(self):
        output = self.run_script(["nth", "nth x", "nth 1 2", "nth -1", "nthx 1", ".exit"])
        self.assertEqual(output[:3], ["db > Syntax error. Could not parse statement."] * 3)
        self.assertEqual(output[3], "db > ID must be positive.")
        self.assertEqual(output[4], "db > Unrecognized keyword at start of 'nthx 1'.")

    def test_median_prints_middle_row_in_key_order(self):
        output = self.run_script(["median", "insert 9 i i@x", "median", "insert 2 b b@x", "median",
                                  "insert 5 e e@x", "median", ".exit"])
        rows = [line.removeprefix("db > ") for line in output if "(" in line]
        # 1 row -> 9; 2 rows -> lower (2); 3 rows -> middle (5)
        self.assertEqual(rows, ["(9, i, i@x)", "(2, b, b@x)", "(5, e, e@x)"])

    def test_median_across_leaves(self):
        inserts = [f"insert {i} u{i} u{i}@x" for i in range(60, 0, -1)]
        output = self.run_script(inserts + ["median", ".exit"])
        rows = [line.removeprefix("db > ") for line in output if "(" in line and "u" in line]
        self.assertEqual(rows, ["(30, u30, u30@x)"])

    def test_median_rejects_arguments(self):
        output = self.run_script(["median 1", "medianx", ".exit"])
        self.assertEqual(output[0], "db > Syntax error. Could not parse statement.")
        self.assertEqual(output[1], "db > Unrecognized keyword at start of 'medianx'.")

    def test_rank_counts_rows_with_smaller_ids(self):
        output = self.run_script(["rank 5", "insert 2 b b@x", "insert 5 e e@x", "insert 9 i i@x",
                                  "rank 0", "rank 2", "rank 3", "rank 5", "rank 9", "rank 10",
                                  "rank 4294967295", ".exit"])
        ranks = [line.removeprefix("db > ") for line in output if "Rank:" in line]
        self.assertEqual(ranks, ["Rank: 0", "Rank: 0", "Rank: 0", "Rank: 1", "Rank: 1", "Rank: 2",
                                 "Rank: 3", "Rank: 3"])

    def test_rank_across_leaves_matches_position_in_key_order(self):
        inserts = [f"insert {i * 2} u{i} u{i}@x" for i in range(1, 61)]
        probes = (1, 2, 3, 59, 60, 61, 119, 120, 121)
        output = self.run_script(inserts + [f"rank {i}" for i in probes] + [".exit"])
        ranks = [line.removeprefix("db > ") for line in output if "Rank:" in line]
        expected = [f"Rank: {sum(1 for k in range(2, 121, 2) if k < i)}" for i in probes]
        self.assertEqual(ranks, expected)

    def test_rank_persists_and_rejects_bad_arguments(self):
        self.run_script(["insert 1 a a@x", "insert 2 b b@x", ".exit"])
        output = self.run_script(["rank 2", "rank", "rank x", "rank 1 2", "rank -1", "rankx 1", ".exit"])
        self.assertEqual(output[0], "db > Rank: 1")
        self.assertEqual(output[1], "Executed.")
        self.assertEqual(output[2:5], ["db > Syntax error. Could not parse statement."] * 3)
        self.assertEqual(output[5], "db > ID must be positive.")
        self.assertEqual(output[6], "db > Unrecognized keyword at start of 'rankx 1'.")

    def test_help_lists_commands_and_keeps_session_alive(self):
        output = self.run_script([".help", ".help now", "insert 1 a a@x", "count", ".exit"])
        self.assertEqual(output[0], "db > Commands:")
        listing = "\n".join(output[1:21])
        for command in ("insert", "select", "update", "count", "head", "tail", "exists", "next", "prev", "rank", "nth", "median", "min | max", ".btree", ".constants", ".stats", ".schema", ".dump", ".help", ".exit"):
            self.assertIn(command, listing)
        self.assertEqual(output[21], "db > Unrecognized command '.help now'.")
        self.assertIn("db > Count: 1", output)

    def test_dump_prints_inserts_in_key_order(self):
        output = self.run_script([".dump", "insert 5 e e@x", "insert 2 b b@x", "insert 9 i i@x", ".dump", ".dump now", ".exit"])
        dumped = [line.removeprefix("db > ") for line in output if line.removeprefix("db > ").startswith("insert ")]
        self.assertEqual(dumped, ["insert 2 b b@x", "insert 5 e e@x", "insert 9 i i@x"])
        self.assertIn("db > Unrecognized command '.dump now'.", output)

    def test_dump_output_rebuilds_the_same_rows_across_leaves(self):
        ids = random.Random(7).sample(range(1, 200), 60)
        original = self.run_script([f"insert {i} u{i} u{i}@x" for i in ids] + ["select", ".dump", ".exit"])
        dumped = [line.removeprefix("db > ") for line in original if line.removeprefix("db > ").startswith("insert ")]
        self.assertEqual([int(line.split()[1]) for line in dumped], sorted(ids))
        rows = [line.removeprefix("db > ") for line in original if line.removeprefix("db > ").startswith("(")]
        with tempfile.TemporaryDirectory() as tmp:
            script = "\n".join(dumped + ["select", ".exit"]) + "\n"
            result = subprocess.run(
                [str(BINARY), os.path.join(tmp, "copy.db")], input=script, capture_output=True, text=True, timeout=30
            )
        replayed = [line.removeprefix("db > ") for line in result.stdout.split("\n") if line.removeprefix("db > ").startswith("(")]
        self.assertEqual(replayed, rows)

    def test_schema_prints_columns_and_rejects_arguments(self):
        output = self.run_script([".schema", ".schema extra", ".exit"])
        self.assertEqual(
            output,
            [
                "db > Schema:",
                "  id        UINT32 PRIMARY KEY",
                "  username  VARCHAR(32)",
                "  email     VARCHAR(255)",
                "db > Unrecognized command '.schema extra'.",
                "db > ",
            ],
        )

    def test_stats_on_empty_and_single_leaf_table(self):
        output = self.run_script([".stats", "insert 1 a a@x", ".stats", ".exit"])
        self.assertEqual(
            output[:5], ["db > Stats:", "Rows: 0", "Leaves: 1", "Height: 1", "Pages: 1"]
        )
        self.assertIn("db > Stats:", output)
        self.assertEqual(output[-5:-1], ["Rows: 1", "Leaves: 1", "Height: 1", "Pages: 1"])

    def test_stats_agree_with_btree_after_splits(self):
        ids = list(range(1, 101))
        random.Random(3).shuffle(ids)
        script = [f"insert {i} u{i} u{i}@x" for i in ids] + [".stats", ".btree", ".exit"]
        output = self.run_script(script)
        start = output.index("db > Stats:")
        stats = dict(line.split(": ") for line in output[start + 1 : start + 5])
        tree_start = output.index("db > Tree:")
        tree = parse_tree(output[tree_start + 1 : -1])

        def leaves(node):
            return 1 if node["type"] == "leaf" else sum(leaves(c) for c in node["children"])

        def height(node):
            return 1 if node["type"] == "leaf" else 1 + height(node["children"][0])

        self.assertEqual(stats["Rows"], "100")
        self.assertEqual(int(stats["Leaves"]), leaves(tree))
        self.assertEqual(int(stats["Height"]), height(tree))
        self.assertGreater(int(stats["Pages"]), int(stats["Leaves"]))

    def test_stats_with_arguments_is_unrecognized(self):
        output = self.run_script([".stats now", ".exit"])
        self.assertEqual(output[0], "db > Unrecognized command '.stats now'.")

    def test_update_replaces_an_existing_row(self):
        output = self.run_script(
            ["insert 1 a a@x.com", "insert 2 b b@x.com", "update 1 alice alice@x.com", "select", ".exit"]
        )
        self.assertIn("db > Executed.", output)
        self.assertIn("db > (1, alice, alice@x.com)", output)
        self.assertIn("(2, b, b@x.com)", output)

    def test_update_missing_key_is_an_error(self):
        output = self.run_script(["update 5 a a@x.com", "count", ".exit"])
        self.assertEqual(output[0], "db > Error: Key not found.")
        self.assertIn("db > Count: 0", output)

    def test_update_persists_and_validates_input(self):
        self.run_script(["insert 7 old old@x.com", "update 7 new new@x.com", ".exit"])
        output = self.run_script(["select 7", "update 7 only", "update -1 a b", ".exit"])
        self.assertEqual(output[0], "db > (7, new, new@x.com)")
        self.assertIn("db > Syntax error. Could not parse statement.", output)
        self.assertIn("db > ID must be positive.", output)

    def test_update_across_many_leaves(self):
        cmds = [f"insert {i} u{i} e{i}@x.com" for i in range(1, 60)]
        cmds += [f"update {i} v{i} f{i}@x.com" for i in range(1, 60, 7)]
        cmds += ["select 1 59", ".exit"]
        output = self.run_script(cmds)
        self.assertIn("(8, v8, f8@x.com)", output)
        self.assertIn("(9, u9, e9@x.com)", output)

    def test_min_and_max_on_empty_table_print_nothing(self):
        output = self.run_script(["min", "max", ".exit"])
        self.assertEqual(output, ["db > Executed.", "db > Executed.", "db > "])

    def test_min_and_max_return_extreme_rows(self):
        output = self.run_script(["insert 5 mid m@x", "insert 9 high h@x", "insert 2 low l@x", "max", "min", ".exit"])
        self.assertEqual(output[3], "db > (9, high, h@x)")
        self.assertEqual(output[5], "db > (2, low, l@x)")

    def test_max_matches_largest_id_across_many_leaves(self):
        ids = random.Random(3).sample(range(1, 2000), 400)
        self.run_script([f"insert {i} u{i} e{i}@x" for i in ids] + [".exit"])
        output = self.run_script(["max", "min", ".exit"])
        self.assertEqual(output[0], f"db > ({max(ids)}, u{max(ids)}, e{max(ids)}@x)")
        self.assertEqual(output[2], f"db > ({min(ids)}, u{min(ids)}, e{min(ids)}@x)")

    def test_min_max_boundary_ids_and_arguments(self):
        output = self.run_script(["insert 4294967295 top t@x", "insert 0 bottom b@x", "max", "min",
                                  "max 1", "mins", ".exit"])
        self.assertEqual(output[2], "db > (4294967295, top, t@x)")
        self.assertEqual(output[4], "db > (0, bottom, b@x)")
        self.assertEqual(output[6], "db > Syntax error. Could not parse statement.")
        self.assertEqual(output[7], "db > Unrecognized keyword at start of 'mins'.")


if __name__ == "__main__":
    unittest.main()
