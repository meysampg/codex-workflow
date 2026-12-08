"""Cart pricing. Amounts are integer cents."""


def subtotal(items):
    return sum(item["price"] * item["qty"] for item in items)


def average_item_price(items):
    return subtotal(items) // sum(item["qty"] for item in items)


def total(items, tax_percent=0):
    amount = subtotal(items)
    return amount + amount * tax_percent // 100


def summary(items, tax_percent=0):
    return {
        "subtotal": subtotal(items),
        "average": average_item_price(items),
        "total": total(items, tax_percent),
    }
