import unittest

from shop.pricing import summary, total

ITEMS = [{"name": "pen", "price": 150, "qty": 2}, {"name": "pad", "price": 400, "qty": 1}]


class PricingTest(unittest.TestCase):
    def test_total_with_tax(self):
        self.assertEqual(total(ITEMS, 10), 770)

    def test_summary(self):
        self.assertEqual(summary(ITEMS), {"subtotal": 700, "average": 233, "total": 700})


if __name__ == "__main__":
    unittest.main()
