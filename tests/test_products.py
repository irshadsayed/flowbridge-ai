def test_product_crud_lifecycle(client):
    created = client.post("/products", json={"sku": "CABL-003", "name": "USB Cable", "price_cents": 899, "stock": 10})
    assert created.status_code == 201
    product_id = created.json()["id"]

    assert client.get(f"/products/{product_id}").json()["name"] == "USB Cable"
    assert len(client.get("/products").json()) == 1

    patched = client.patch(f"/products/{product_id}", json={"stock": 25, "price_cents": 999})
    assert patched.status_code == 200
    assert patched.json()["stock"] == 25 and patched.json()["price_cents"] == 999
    assert patched.json()["name"] == "USB Cable"  # untouched fields stay

    assert client.delete(f"/products/{product_id}").status_code == 204
    assert client.get(f"/products/{product_id}").status_code == 404


def test_duplicate_sku_is_a_conflict(client):
    body = {"sku": "CABL-003", "name": "USB Cable", "price_cents": 899, "stock": 1}
    assert client.post("/products", json=body).status_code == 201
    response = client.post("/products", json=body)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "sku_exists"


def test_product_validation(client):
    response = client.post("/products", json={"sku": "ok-sku", "name": "X", "price_cents": 100})
    assert response.status_code == 422  # lowercase SKU is not allowed
    assert client.post("/products", json={"sku": "GOOD-1", "name": "X", "price_cents": 0}).status_code == 422
    assert client.post("/products", json={"sku": "GOOD-1", "name": "X", "price_cents": 5, "stock": -1}).status_code == 422


def test_missing_product_returns_404(client):
    response = client.get("/products/999")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "product_not_found"
