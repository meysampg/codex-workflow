import json


def load_cart(path):
    with open(path) as f:
        return json.load(f)


def save_cart(path, cart):
    with open(path, "w") as f:
        json.dump(cart, f, indent=2)
