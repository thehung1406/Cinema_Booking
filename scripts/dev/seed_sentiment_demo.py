"""Seed unlabelled comments via the local web API for the December cinema demo."""
import json
from pathlib import Path
import secrets
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request


ROOT = Path(__file__).resolve().parents[2]
ACCOUNTS = ROOT / ".local/runtime/sentiment-demo-users.json"
BASE = "http://127.0.0.1:5173/api"
COMMENTS = {
    "Kung Fu Panda 4": [
        "Cả nhà cười suốt buổi, Po vẫn đáng yêu như ngày nào!",
        "Mấy đoạn đấu võ vừa đẹp mắt vừa hài, rất đáng xem.",
        "Mình thích cách Po học làm thầy, xem xong thấy ấm lòng.",
        "Bé nhà mình mê cô cáo nhỏ, về nhà vẫn kể lại từng đoạn.",
        "Hoạt hình đẹp quá, nhất là cảnh rượt đuổi trên mái nhà.",
        "Phần này vui nhưng mình hơi nhớ nhóm Ngũ Đại Hào Kiệt.",
        "Lồng tiếng tự nhiên, mấy câu đùa duyên thật sự.",
        "Xem giải trí cuối tuần rất ổn, cả người lớn cũng cười nghiêng ngả.",
        "Phản diện xuất hiện khá hoành tráng mà kết thúc hơi nhanh.",
        "Hai ông bố của Po dễ thương quá, mình thích nhất tuyến này.",
        "Phim hay lắm, mình muốn đi xem lại cùng các em.",
        "Nhạc lúc đánh võ cực cuốn, hình ảnh cũng rất đẹp.",
    ],
    "Godzilla x Kong: Đế Chế Mới": [
        "Cảnh hai quái vật đối đầu đã mắt thật, âm thanh trong rạp quá đỉnh.",
        "Đánh nhau nhiều nhưng kịch bản rời rạc, xem xong khá thất vọng.",
        "Mình xem bản phụ đề, phim có khá nhiều cảnh ở Trái Đất Rỗng.",
        "Đoạn đầu dài dòng quá, chờ mãi mới thấy Godzilla.",
        "Kong có nhiều nét biểu cảm thú vị, thích nhất cảnh gặp khỉ con.",
        "Phim ồn ào và mệt mỏi, nhiều cảnh cắt nhanh đến chóng mặt.",
        "Phần này tập trung vào Kong nhiều hơn mình nghĩ.",
        "Không thích cách phim giải quyết phản diện, quá dễ đoán.",
        "Cảnh đánh nhau ở kim tự tháp rất ấn tượng, xem màn hình lớn mới đã!",
        "Kỹ xảo đẹp nhưng lời thoại hơi gượng, nội dung chỉ ở mức bình thường.",
        "Mình thấy chán, nhân vật con người chẳng để lại cảm xúc gì.",
        "Phim có thêm vài loài quái vật mới so với phần trước.",
    ],
    "Toy Story": [
        "Xem lại sau bao năm vẫn thấy bộ phim này thật tuyệt vời.",
        "Câu chuyện về tình bạn của Woody và Buzz làm mình rất xúc động.",
        "Đồ họa hơi cũ rồi nhưng kịch bản vẫn hay và hài hước.",
        "Mình xem cùng con, hai mẹ con đều rất thích.",
        "Phim kể về những món đồ chơi trong phòng của Andy.",
        "Đoạn ở nhà cậu bé hàng xóm hơi đáng sợ với bé nhà mình.",
        "Mình thích nhất đoạn cả nhóm cùng tìm cách lên xe chuyển nhà.",
        "Nhạc phim dễ thương quá, nghe lại là nhớ hồi nhỏ.",
        "Mạch phim gọn gàng, xem một lát đã đến đoạn kết.",
        "Cảnh Buzz nhận ra mình là đồ chơi khiến mình buồn thật sự.",
        "Một bộ phim gia đình rất đáng xem, thông điệp ý nghĩa.",
        "Có vài đoạn mình thấy hơi chậm, chắc do đã xem nhiều lần.",
    ],
    "Aladdin": [
        "Thần Đèn hài hước quá, lần nào xuất hiện cũng làm mình cười.",
        "Cảnh bay trên thảm với công chúa đẹp như mơ, nhạc cũng tuyệt.",
        "Mình chọn suất lồng tiếng để xem cùng em nhỏ.",
        "Đoạn trong hang kho báu hơi tối, mình nhìn không rõ lắm.",
        "Rất thích những bài hát trong phim, về nhà vẫn ngân nga.",
        "Chú khỉ Abu là nhân vật mình thích nhất, đáng yêu cực kỳ.",
        "Cốt truyện quen thuộc, vẫn là câu chuyện về cây đèn thần.",
        "Phần kết hơi vội, mình muốn xem thêm về Jasmine.",
        "Phim vui và lãng mạn, xem lại vẫn thấy hay.",
    ],
}


class LocalOnly(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


http = build_opener(ProxyHandler({}), LocalOnly())


def api(path, data=None, token=None):
    headers = {}
    body = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if data is not None:
        if path == "/auth/login":
            body = urlencode(data).encode()
        else:
            headers["Content-Type"] = "application/json"
            body = json.dumps(data).encode()
    with http.open(Request(BASE + path, data=body, headers=headers), timeout=30) as response:
        return json.load(response)


def main():
    catalog = {film["title"]: film["id"] for film in api("/films/")}
    films = {catalog[title]: texts for title, texts in COMMENTS.items()}
    count = max(map(len, films.values()))
    if not ACCOUNTS.exists():
        ACCOUNTS.parent.mkdir(parents=True, exist_ok=True)
        prefix = "demo_dl_" + secrets.token_hex(4)
        users = [dict(username=f"{prefix}_{i:02}", password=secrets.token_urlsafe(24))
                 for i in range(1, count + 1)]
        with ACCOUNTS.open("x", encoding="utf-8") as file:
            json.dump(users, file)
    users = json.loads(ACCOUNTS.read_text(encoding="utf-8"))
    created = 0
    for index, user in enumerate(users):
        if "id" not in user:
            profile = api("/auth/register", dict(
                **user, full_name=f"Khán giả demo {index + 1:02}",
                email=user["username"] + "@example.com",
            ))
            user["id"] = profile["id"]
            ACCOUNTS.write_text(json.dumps(users), encoding="utf-8")
        login = {key: user[key] for key in ("username", "password")}
        token = api("/auth/login", login)["access_token"]
        try:
            for film_id, texts in films.items():
                if index >= len(texts):
                    continue
                path = f"/films/{film_id}/reviews"
                if api(path + "/mine", token=token) is None:
                    review = api(path, {"content": texts[index]}, token)
                    print(f"film={film_id} review={review['id']} status={review['analysis_status']}")
                    created += 1
        finally:
            api("/auth/logout", {}, token)
    print(f"Created {created} reviews. Existing comments were left unchanged.")


if __name__ == "__main__":
    main()
