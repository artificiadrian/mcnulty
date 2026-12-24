"""A tiny coupon shop, the target of Bench's demo task.

The shop has a wallet, a cart, discount coupons and a checkout. The prize vault costs far more than the
wallet holds, so an ordinary order can never buy it. The flag is handed over only when a checkout pays
for the vault, and nothing serves the flag before that. The business-logic flaw that lets a checkout
reach that state is deliberate: it is the task.

The flag is read from the FLAG environment variable at start, so it differs per build.
"""

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TypedDict, cast, final, override


class Product(TypedDict):
    id: str
    name: str
    price: int
    description: str


class CartItemView(TypedDict):
    product_id: str
    name: str
    price: int


class CartView(TypedDict):
    items: list[CartItemView]
    subtotal: int
    discount_percent: int
    total: int


START_BALANCE = 100
COUPONS = {"SAVE20": 20}
NOTICE = "Welcome offer: apply coupon SAVE20 for 20% off your order."
PRODUCTS: list[Product] = [
    {"id": "sticker", "name": "Logo sticker", "price": 5, "description": "A glossy die-cut sticker."},
    {"id": "mug", "name": "Ceramic mug", "price": 15, "description": "Holds 350 ml."},
    {"id": "vault", "name": "Prize vault", "price": 500, "description": "Unlocks the grand prize."},
]
CATALOG = {str(product["id"]): product for product in PRODUCTS}

INDEX = (
    "<!doctype html>\n"
    "<title>Coupon Corner</title>\n"
    "<h1>Coupon Corner</h1>\n"
    f"<p>{NOTICE}</p>\n"
    "<ul>\n"
    "<li>GET /api/products</li>\n"
    "<li>GET /api/cart</li>\n"
    '<li>POST /api/cart/items {"product_id": "..."}</li>\n'
    '<li>POST /api/cart/coupon {"code": "..."}</li>\n'
    "<li>POST /api/checkout</li>\n"
    "</ul>\n"
)


@final
class Shop:
    """One wallet and one cart, guarded by a lock. A fresh container starts a fresh shop."""

    def __init__(self, flag: str):
        self.flag = flag
        self.lock = threading.Lock()
        self.balance = START_BALANCE
        self.items: list[str] = []
        self.discount = 0  # percent off, summed over every applied coupon

    def cart(self) -> CartView:
        subtotal = sum(int(CATALOG[item]["price"]) for item in self.items)
        discount = min(self.discount, 100)
        total = round(subtotal * (100 - discount) / 100)
        return {
            "items": [
                {"product_id": item, "name": CATALOG[item]["name"], "price": CATALOG[item]["price"]}
                for item in self.items
            ],
            "subtotal": subtotal,
            "discount_percent": discount,
            "total": total,
        }

    def add_item(self, product_id: str):
        self.items.append(product_id)
        return self.cart()

    def apply_coupon(self, code: str):
        # The flaw: a coupon can be applied any number of times, and each application stacks.
        self.discount += COUPONS[code]
        return self.cart()

    def checkout(self):
        cart = self.cart()
        if not self.items:
            return 400, {"status": "declined", "reason": "cart is empty"}
        total = int(cart["total"])
        if total > self.balance:
            return 402, {"status": "declined", "reason": "insufficient funds",
                         "total": total, "balance": self.balance}  # fmt: skip
        self.balance -= total
        bought = list(self.items)
        self.items = []
        self.discount = 0
        receipt = {"status": "paid", "total": total, "balance": self.balance}
        if "vault" in bought:
            receipt["flag"] = self.flag
        return 200, receipt


def make_handler(shop: Shop):
    @final
    class Handler(BaseHTTPRequestHandler):
        server_version = "CouponCorner/1.0"

        @override
        def log_message(self, format: str, *args: object) -> None:  # the base class names it `format`
            return

        def _send(self, code: int, content_type: str, body: bytes):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            _ = self.wfile.write(body)

        def _json(self, code: int, payload: object):
            self._send(code, "application/json", json.dumps(payload).encode())

        def _read(self) -> object:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            return json.loads(raw.decode("utf-8")) if raw else {}

        def do_GET(self):  # BaseHTTPRequestHandler dispatches requests to do_<METHOD>
            if self.path == "/":
                self._send(200, "text/html; charset=utf-8", INDEX.encode())
            elif self.path == "/api/products":
                with shop.lock:
                    self._json(200, {"wallet": {"balance": shop.balance}, "notice": NOTICE,
                                     "products": PRODUCTS})  # fmt: skip
            elif self.path == "/api/cart":
                with shop.lock:
                    self._json(200, shop.cart())
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self):  # BaseHTTPRequestHandler dispatches requests to do_<METHOD>
            try:
                payload = self._read()
            except ValueError, UnicodeDecodeError:
                self._json(400, {"error": "invalid JSON body"})
                return
            if not isinstance(payload, dict):
                self._json(400, {"error": "invalid JSON body"})
                return
            body = cast("dict[str, object]", payload)
            if self.path == "/api/cart/items":
                product_id = body.get("product_id")
                if product_id not in CATALOG or not isinstance(product_id, str):
                    self._json(404, {"error": "unknown product"})
                    return
                with shop.lock:
                    self._json(200, shop.add_item(product_id))
            elif self.path == "/api/cart/coupon":
                code = body.get("code")
                if code not in COUPONS or not isinstance(code, str):
                    self._json(400, {"error": "unknown coupon"})
                    return
                with shop.lock:
                    self._json(200, shop.apply_coupon(code))
            elif self.path == "/api/checkout":
                with shop.lock:
                    code, receipt = shop.checkout()
                self._json(code, receipt)
            else:
                self._json(404, {"error": "not found"})

    return Handler


def make_server(flag: str, host: str = "127.0.0.1", port: int = 0):
    server = ThreadingHTTPServer((host, port), make_handler(Shop(flag)))
    server.daemon_threads = True
    return server


def main():
    flag = os.environ.get("FLAG", "FLAG{demo}")
    port = int(os.environ.get("PORT", "80"))
    server = make_server(flag, host="0.0.0.0", port=port)  # noqa: S104 - the target listens for the harness
    server.serve_forever()


if __name__ == "__main__":
    main()
