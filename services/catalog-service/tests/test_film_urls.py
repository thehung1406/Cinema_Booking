import pytest
from pydantic import ValidationError

from catalog_service.schemas import FilmWrite
from catalog_support import HEADERS, film_body


@pytest.mark.parametrize(("field", "url"), [
    ("image", "javascript:"),
    ("image", "data:,fixture"),
    ("image", "http://images.example.test/poster.jpg"),
    ("image", "//images.example.test/poster.jpg"),
    ("image", "https://user@images.example.test/poster.jpg"),
    ("image", "/poster\t.jpg"),
    ("image", "/poster\\image.jpg"),
    ("image", "https:///images.example.test/poster.jpg"),
    ("trailer", "javascript:"),
    ("trailer", "data:,fixture"),
    ("trailer", "/trailer"),
    ("trailer", "https://video.example.test/embed/abcdefghijk"),
    ("trailer", "https://www.youtube.com.example.test/embed/abcdefghijk"),
    ("trailer", "https://www.youtube.com:8443/embed/abcdefghijk"),
    ("trailer", "https://www.youtube.com/other/abcdefghijk"),
    ("trailer", "https://www.youtube.com/watch?v=abcdefghijk&v=abcdefghijk"),
    ("trailer", "https://www.youtube.com/watch?v=short"),
    ("trailer", "https://www.youtube.com/embed/abcdefghijk?q=" + "a " * 100 + "b"),
])
def test_film_write_rejects_invalid_url(field, url):
    with pytest.raises(ValidationError) as error:
        FilmWrite.model_validate(film_body(**{field: url}))
    assert error.value.errors()[0]["loc"] == (field,)


@pytest.mark.parametrize(("image", "trailer", "expected"), [
    ("/posters/film.jpg?size=2", "https://www.youtube.com/watch?v=abcdefghijk",
     "https://www.youtube.com/embed/abcdefghijk"),
    ("https://images.example.test/poster.jpg", "https://www.youtube-nocookie.com/embed/abcdefghijk?start=1",
     "https://www.youtube-nocookie.com/embed/abcdefghijk?start=1"),
    (None, "HTTPS://WWW.YOUTUBE.COM:443/foo/../embed/abcdefghijk",
     "https://www.youtube.com/embed/abcdefghijk"),
    (None, "https://player.vimeo.com/video/12345?h=public-test",
     "https://player.vimeo.com/video/12345?h=public-test"),
    (None, "HTTPS://PLAYER.VIMEO.COM:443/video/12345",
     "https://player.vimeo.com/video/12345"),
])
def test_film_write_keeps_safe_posters_and_canonical_trailers(image, trailer, expected):
    body = FilmWrite.model_validate(film_body(image=image, trailer=trailer))
    assert body.image == image
    assert body.trailer == expected


def test_blank_optional_media_are_stored_as_null():
    body = FilmWrite.model_validate(film_body(image=" ", trailer=""))
    assert body.image is None
    assert body.trailer is None


@pytest.mark.parametrize("field", ["image", "trailer"])
@pytest.mark.parametrize(("method", "path"), [("POST", "/admin/films"), ("PUT", "/admin/films/1")])
def test_film_admin_rejects_invalid_media_before_write(catalog_client, method, path, field):
    response = catalog_client.request(method, path, headers=HEADERS,
                                      json=film_body(title="Invalid media", **{field: "javascript:"}))
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", field]
    assert catalog_client.get("/films/").json()[0]["title"] == "Catalog Film"


def test_film_admin_saves_the_canonical_embed_url(catalog_client):
    response = catalog_client.put("/admin/films/1", headers=HEADERS, json=film_body(
        image="/posters/film.jpg", trailer="https://www.youtube.com/watch?v=abcdefghijk"))
    assert response.status_code == 200
    film = catalog_client.get("/films/1").json()
    assert film["image"] == "/posters/film.jpg"
    assert film["trailer"] == "https://www.youtube.com/embed/abcdefghijk"
