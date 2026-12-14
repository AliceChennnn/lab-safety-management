import re
from datetime import timedelta

from django.utils import timezone


def assert_database_order(case, client, url, model, ids):
    """先验证相同时间按主键倒序，再让最小主键跨页移至首位，验证时间优先。"""
    assert_request_pages(case, client, url, ids[::-1])
    model.objects.filter(pk=ids[0]).update(created_at=timezone.now() + timedelta(seconds=1))
    assert_request_pages(case, client, url, [ids[0], *ids[:0:-1]])


def assert_request_pages(case, client, url, expected_ids):
    """核对页面切分、导航和每个详情链接。排序预期由调用方独立提供。"""
    case.assertEqual(len(expected_ids), 21)
    for number, ids in ((1, expected_ids[:20]), (2, expected_ids[20:])):
        response = client.get(url, {"page": number})
        case.assertEqual(response.status_code, 200)
        page = response.context["page_obj"]
        case.assertEqual((page.number, page.paginator.count, page.paginator.num_pages), (number, 21, 2))
        case.assertEqual([row["id"] for row in page], ids)
        links = re.findall(r'<h2><a href="([^"]+)">', response.content.decode())
        case.assertEqual(links, [f"{url}{pk}/" for pk in ids])
        if number == 1:
            case.assertContains(response, 'href="?page=2" rel="next"', count=1)
            case.assertNotContains(response, 'rel="prev"')
        else:
            case.assertContains(response, 'href="?page=1" rel="prev"', count=1)
            case.assertNotContains(response, 'rel="next"')
