# -*- coding: utf-8 -*-
"""账单解析回归：钱从哪个月出去、算订阅还是充值，都在这层定死。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "collector"))

import collect  # noqa: E402


class BillParseTest(unittest.TestCase):
    def parse(self, rows, **cfg):
        return collect.parse_bill_rows(rows, {"url": "test", **cfg}, "2026-12-02T16:00:00+08:00")

    def test_workbuddy_upgrade_keeps_both_payments(self):
        """11-21 的 ¥140 和 12-01 的 ¥700 都是真付出去的，一笔都不能吞。"""
        rows = [
            ["描述", "类型", "金额", "日期", "状态", "订单号", "时长", "数量"],
            ["套餐赠送积分", "购买", "0.00 CNY", "2025-12-01 12:00:00", "已完成", "20250201000000000000001", "1 个月", "1"],
            ["高级版订阅", "退费", "0.00 CNY", "2025-12-01 12:00:00", "已完成", "1", "-", "1"],
            ["Buddy One VIP订阅", "购买", "700.00 CNY", "2025-12-01 12:00:00", "已完成", "2", "1 个月", "1"],
            ["高级版订阅", "购买", "140.00 CNY", "2025-11-21 12:00:00", "已完成", "3", "1 个月", "1"],
        ]
        got = self.parse(rows)
        self.assertEqual([p["amount"] for p in got], [140.0, 700.0])
        self.assertEqual([p["paid_at"][:10] for p in got], ["2025-11-21", "2025-12-01"])
        self.assertTrue(all(p["cycle"] == "monthly" for p in got))

    def test_zero_amount_and_refund_are_skipped(self):
        rows = [
            ["平台奖励积分", "购买", "0.00 CNY", "2026-08-27 22:35:43", "已完成", "1", "1 个月", "1"],
            ["高级版订阅", "退费", "140.00 CNY", "2025-12-01 12:00:00", "已完成", "2", "-", "1"],
        ]
        self.assertEqual(self.parse(rows), [])

    def test_libtv_year_card_and_topup_are_different_kinds(self):
        """升级单名字里带「积分」，但它是会员年费；Seedance 才是充值包。"""
        rows = [
            ["交易时间", "商品名称", "订单编号", "交易金额", "交易状态", "操作"],
            ["2026/11/01", "【由豪华版VIP 12个月升级】至尊版VIP-50500积分 连续包年",
             "ORD_20261101223743399KFTuU", "¥2806.96", "成功", "开票"],
            ["2026/11/01", "Seedance 2.5 7500积分", "ORD_20261101165551119M34LY", "¥499.00", "成功", "开票"],
            ["2026/10/21", "豪华版VIP 12个月", "ORD_20261021172122145sbtz3", "¥6999.00", "成功", "下载"],
        ]
        got = self.parse(rows)
        self.assertEqual([p["amount"] for p in got], [6999.0, 2806.96, 499.0])
        kinds = {p["plan"]: p["kind"] for p in got}
        self.assertEqual(kinds["豪华版VIP 12个月"], "subscription")
        self.assertEqual(kinds["Seedance 2.5 7500积分"], "topup")
        self.assertTrue(all(p["cycle"] == "yearly" for p in got[:2]))

    def test_grok_english_date_sgd_and_unpaid(self):
        rows = [
            ["Date", "Type", "Reference", "Status", "Amount", "Actions"],
            ["Dec 1, 2026\nLatest", "Subscription", "C84298C3F9", "Paid", "SGD\u00a040.98", ""],
            ["Nov 2, 2026", "Credits top-up", "H38S", "Paid", "$20.00", ""],
            ["Jul 15, 2025", "Subscription", "97879763-0020", "Unpaid", "$20.00", "Pay"],
        ]
        got = self.parse(rows)
        self.assertEqual(len(got), 2)
        sgd = next(p for p in got if p["currency"] == "SGD")
        self.assertEqual(sgd["amount"], 40.98)
        self.assertEqual(sgd["paid_at"][:10], "2026-12-01")
        self.assertEqual(sgd["kind"], "subscription")
        self.assertEqual([p["kind"] for p in got if p["currency"] == "USD"], ["topup"])

    def test_min_amount_filters_integration_charges(self):
        """Devin 发票把 $20 的集成费和 $176.36 的 Max 混在一张表里。"""
        rows = [
            ["Date", "Status", "Amount"],
            ["Nov 24, 2026", "Paid", "$176.36"],
            ["Nov 24, 2026", "Paid", "$20.00"],
        ]
        got = self.parse(rows, minAmount=100)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["amount"], 176.36)

    def test_same_order_not_double_counted(self):
        """翻页边界会把最后一页第一行再抓一次。"""
        row = ["高级版订阅", "购买", "140.00 CNY", "2025-11-21 12:00:00", "已完成", "20250121000000000000001", "1 个月", "1"]
        got = self.parse([row, row])
        self.assertEqual(len(got), 1)


if __name__ == "__main__":
    unittest.main()
