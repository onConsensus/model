"""Reference calculations against published and hand-computed values."""

from __future__ import annotations

from decimal import Decimal as D
from fractions import Fraction as F

import oc_testing
from oc.statistics import reference as ref

LEVEL = D("0.95")


class ReferenceTest(oc_testing.Case):
    def assertInterval(self, found: ref.Interval, low: str, high: str) -> None:
        self.assertEqual(found.low.quantize(D(low)), D(low))
        self.assertEqual(found.high.quantize(D(high)), D(high))

    def test_multipliers(self) -> None:
        self.assertEqual(ref.normal_quantile(LEVEL).quantize(D("1e-12")), D("1.959963984540"))
        self.assertEqual(ref.normal_quantile(D("0.99")).quantize(D("1e-9")), D("2.575829304"))
        # Standard t tables, plus the multiplier that a registered protocol states for
        # ten Bonferroni comparisons at 15 degrees of freedom.
        for level, df, expected in (
            ("0.95", 1, "12.706205"),
            ("0.95", 2, "4.302653"),
            ("0.95", 3, "3.182446"),
            ("0.95", 4, "2.776445"),
            ("0.95", 5, "2.570582"),
            ("0.95", 10, "2.228139"),
            ("0.99", 30, "2.749996"),
            ("0.995", 15, "3.286039"),
        ):
            self.assertEqual(ref.t_quantile(D(level), df).quantize(D("1e-6")), D(expected))

    def test_distribution_functions(self) -> None:
        self.assertEqual(ref.normal_cdf(D(0)), D("0.5"))
        total = ref.normal_cdf(D("1.3")) + ref.normal_cdf(D("-1.3"))
        self.assertEqual(total.quantize(D("1e-25")), D(1))
        self.assertEqual(ref.t_cdf(D(1), 1).quantize(D("1e-25")), D("0.75"))
        self.assertEqual(ref.t_cdf(D(-1), 1).quantize(D("1e-25")), D("0.25"))

    def test_one_proportion(self) -> None:
        # Newcombe, Stat. Med. 17 (1998) 857-872, table I: 81/263 and 15/148.
        self.assertInterval(ref.wilson(81, 263, LEVEL), "0.2553", "0.3662")
        self.assertInterval(ref.wilson(15, 148, LEVEL), "0.0624", "0.1605")
        self.assertInterval(ref.clopper_pearson(81, 263, LEVEL), "0.2527", "0.3676")
        self.assertInterval(ref.clopper_pearson(15, 148, LEVEL), "0.0578", "0.1617")

    def test_no_events(self) -> None:
        # Exact upper limit with no event: 1 - 0.025^(1/n).
        self.assertInterval(ref.clopper_pearson(0, 10, LEVEL), "0", "0.308497")
        self.assertInterval(ref.clopper_pearson(10, 10, LEVEL), "0.691503", "1")
        self.assertInterval(ref.wilson(0, 20, LEVEL), "0", "0.1611")
        self.assertEqual(ref.wilson(20, 20, LEVEL).high, 1)

    def test_difference(self) -> None:
        # Newcombe, Stat. Med. 17 (1998) 873-890, table II, example (a), method 10.
        difference, interval = ref.newcombe((48, 80), (56, 70), LEVEL)
        self.assertEqual(difference, F(1, 5))
        self.assertInterval(interval, "0.0524", "0.3339")

    def test_paired(self) -> None:
        # By hand: 6/52 and 16/52, half width 1.959964 * sqrt((22/52 - (10/52)^2) / 52).
        difference, interval = ref.paired_difference(5, 15, 50, LEVEL)
        self.assertEqual(difference, F(1, 5))
        self.assertInterval(interval, "0.023422", "0.361194")
        # 2 * (1 + 20 + 190 + 1140 + 4845 + 15504) / 2^20
        self.assertEqual(ref.mcnemar(5, 15), F(2 * 21700, 2**20))
        self.assertEqual(ref.mcnemar(15, 5), ref.mcnemar(5, 15))
        self.assertEqual((ref.mcnemar(0, 0), ref.mcnemar(3, 3)), (1, 1))

    def test_blocks(self) -> None:
        # Mean 3, standard error sqrt(2.5 / 5), multiplier 2.776445.
        mean, interval = ref.block_mean([F(n) for n in range(1, 6)], LEVEL)
        self.assertEqual(mean, 3)
        self.assertInterval(interval, "1.036757", "4.963243")

    def test_smallest_samples(self) -> None:
        # Two blocks: 1.5 -+ 12.706205 * 0.5.
        _, interval = ref.block_mean([F(1), F(2)], LEVEL)
        self.assertInterval(interval, "-4.853102", "7.853102")
        # One trial with one event: the lower limit is 0.025.
        self.assertInterval(ref.clopper_pearson(1, 1, LEVEL), "0.025000", "1")
        limit = ref.MAX_BINOMIAL
        self.assertEqual(ref.clopper_pearson(0, limit, LEVEL).low, 0)

    def test_clusters(self) -> None:
        # Residuals -4, 4, -3, 3: variance 4/3 * 50 / 1600 against 1/160 for free rows.
        p, interval, effect = ref.clustered_proportion([(1, 10), (9, 10), (2, 10), (8, 10)], LEVEL)
        self.assertEqual((p, effect), (F(1, 2), F(20, 3)))
        self.assertEqual((interval.low, interval.high), (0, 1), "0.5 -+ 3.182 * 0.204, clipped")
        self.assertIsNone(ref.clustered_proportion([(0, 5), (0, 5)], LEVEL)[2])

    def test_corrections(self) -> None:
        values = [F(1, 100), F(4, 100), F(3, 100), F(5, 1000)]
        self.assertEqual(ref.adjusted(values, "none"), values)
        times_four = [F(4, 100), F(16, 100), F(12, 100), F(2, 100)]
        self.assertEqual(ref.adjusted(values, "bonferroni"), times_four)
        self.assertEqual(ref.adjusted(values, "holm"), [F(3, 100), F(6, 100), F(6, 100), F(2, 100)])
        self.assertEqual(ref.adjusted([F(1, 2), F(3, 4)], "bonferroni"), [1, 1])

    def test_invalid_input(self) -> None:
        code = "STATISTICS_DATA_INVALID"
        self.assertReason(code, ref.wilson, 1, 0, LEVEL)
        self.assertReason(code, ref.wilson, 6, 5, LEVEL)
        self.assertReason(code, ref.wilson, -1, 5, LEVEL)
        self.assertReason(code, ref.normal_quantile, D(1))
        self.assertReason(code, ref.block_mean, [F(1)], LEVEL)
        self.assertReason(code, ref.clustered_proportion, [(1, 2)], LEVEL)
        self.assertReason(code, ref.t_quantile, LEVEL, 0)
        unavailable = "STATISTICS_METHOD_UNAVAILABLE"
        self.assertReason(unavailable, ref.clopper_pearson, 1, ref.MAX_BINOMIAL + 1, LEVEL)
        self.assertReason(unavailable, ref.mcnemar, 1, ref.MAX_BINOMIAL)
