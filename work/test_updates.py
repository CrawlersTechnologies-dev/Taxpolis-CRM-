from datetime import timedelta

from django.utils import timezone

from leads.test_api import LeadApiTestCase

from .models import Notification


class AllUpdatesTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        now = timezone.now()
        for i in range(30):
            n = Notification.objects.create(recipient=self.anita, text=f'Update {i}')
            Notification.objects.filter(pk=n.pk).update(created_at=now - timedelta(minutes=i))
        Notification.objects.create(recipient=self.dev, text='Not Anita')
        Notification.objects.filter(recipient=self.anita, text__in=['Update 3', 'Update 28']).update(read_at=now)

    def get(self, **q):
        return self.as_(self.anita).get('/api/work/notifications/all', q).json()

    def test_every_update_is_reachable_newest_first_in_pages(self):
        a, b = self.get(), self.get(page=2)
        self.assertEqual((a['total'], a['pages'], len(a['items']), len(b['items'])), (30, 2, 25, 5))
        self.assertEqual(a['items'][0]['text'], 'Update 0')
        self.assertEqual(b['items'][-1]['text'], 'Update 29')

    def test_missed_updates_can_be_listed_on_their_own(self):
        d = self.get(filter='unread')
        self.assertEqual(d['total'], 28)
        self.assertTrue(all(not i['read'] for i in d['items']))
        self.assertEqual(d['unread'], 28)

    def test_search_and_bad_page_numbers(self):
        self.assertEqual(self.get(q='Update 2')['total'], 11)  # 2 and 20 to 29
        self.assertEqual(self.get(page='x')['page'], 1)
        self.assertEqual(self.get(page=99)['items'], [])

    def test_reading_the_list_does_not_mark_anything_read_and_nobody_sees_others(self):
        self.get()
        self.assertEqual(Notification.objects.filter(recipient=self.anita, read_at__isnull=True).count(), 28)
        self.assertEqual(self.as_(self.dev).get('/api/work/notifications/all').json()['total'], 1)
        self.assertEqual(self.client.__class__().get('/api/work/notifications/all').status_code, 401)

    def test_one_update_can_be_marked_read_without_touching_the_rest(self):
        first = Notification.objects.filter(recipient=self.anita, read_at__isnull=True).first()
        r = self.as_(self.anita).post('/api/work/notifications', {'id': first.pk}, format='json')
        self.assertEqual(r.json()['unread'], 27)
        theirs = Notification.objects.get(recipient=self.dev)
        self.as_(self.anita).post('/api/work/notifications', {'id': theirs.pk}, format='json')
        theirs.refresh_from_db()
        self.assertIsNone(theirs.read_at)  # someone else's update cannot be marked
        self.assertEqual(self.as_(self.anita).post('/api/work/notifications', {}, format='json').json()['unread'], 0)
