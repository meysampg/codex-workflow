import argparse

from shop.pricing import summary
from shop.storage import load_cart, save_cart


def main(argv=None):
    parser = argparse.ArgumentParser(prog="shop")
    sub = parser.add_subparsers(dest="command", required=True)
    show = sub.add_parser("show")
    show.add_argument("cart")
    add = sub.add_parser("add")
    add.add_argument("cart")
    add.add_argument("name")
    add.add_argument("price", type=int)
    add.add_argument("qty", type=int)
    args = parser.parse_args(argv)

    cart = load_cart(args.cart)
    if args.command == "add":
        cart["items"].append({"name": args.name, "price": args.price, "qty": args.qty})
        save_cart(args.cart, cart)
    result = summary(cart["items"], cart.get("tax_percent", 0))
    for key, value in result.items():
        print(f"{key}: {value}")


if __name__ == "__main__":
    main()
