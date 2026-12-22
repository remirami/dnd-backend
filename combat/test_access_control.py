"""Combat endpoints require login and only expose the caller's own sessions."""
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from combat.models import CombatAction, CombatLog, CombatParticipant, CombatSession


class CombatAccessControlTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='owner', password='pass12345')
        self.other = User.objects.create_user(username='other', password='pass12345')
        self.staff = User.objects.create_user(username='staff', password='pass12345', is_staff=True)

        self.session = self.make_session(self.owner)
        self.target = self.session.participants.get()
        self.action = CombatAction.objects.create(
            combat_session=self.session, actor=self.target, action_type='attack',
            round_number=1, turn_number=0,
        )
        self.log = CombatLog.objects.create(combat_session=self.session)

        self.session_url = f'/api/combat/sessions/{self.session.pk}/'
        self.participant_url = f'/api/combat/participants/{self.target.pk}/'

    def make_session(self, user):
        session = CombatSession.objects.create(created_by=user, status='active', current_round=1)
        CombatParticipant.objects.create(
            combat_session=session, participant_type='enemy',
            initiative=10, current_hp=20, max_hp=20, armor_class=12,
        )
        return session

    def client_for(self, user=None):
        client = APIClient()
        if user:
            client.force_authenticate(user=user)
        return client

    def detail_urls(self):
        return [
            self.session_url,
            self.participant_url,
            f'/api/combat/actions/{self.action.pk}/',
            f'/api/combat/logs/{self.log.pk}/',
        ]

    def assert_untouched(self):
        self.target.refresh_from_db()
        self.assertEqual(self.target.current_hp, 20)
        self.assertEqual(self.target.combat_session_id, self.session.pk)
        self.assertTrue(CombatSession.objects.filter(pk=self.session.pk, status='active').exists())

    def attempt_changes(self, client):
        return [
            client.delete(self.session_url),
            client.patch(self.session_url, {'status': 'ended'}, format='json'),
            client.post(f'{self.session_url}end/'),
            client.post(f'{self.session_url}next_turn/'),
            client.delete(self.participant_url),
            client.patch(self.participant_url, {'current_hp': 1}, format='json'),
            client.post(f'{self.participant_url}damage/', {'amount': 5}, format='json'),
        ]

    def test_anonymous_is_rejected(self):
        client = self.client_for()
        for kind in ('sessions', 'participants', 'actions', 'logs'):
            self.assertEqual(client.get(f'/api/combat/{kind}/').status_code, 401, kind)
        for url in self.detail_urls():
            self.assertEqual(client.get(url).status_code, 401, url)
        for response in self.attempt_changes(client):
            self.assertEqual(response.status_code, 401)
        self.assertEqual(client.post('/api/combat/sessions/', {}, format='json').status_code, 401)
        self.assertEqual(client.post('/api/combat/sessions/practice_mode/', {}, format='json').status_code, 401)
        self.assert_untouched()

    def test_other_user_cannot_see_or_change(self):
        client = self.client_for(self.other)
        for url in self.detail_urls():
            self.assertEqual(client.get(url).status_code, 404, url)
        for response in self.attempt_changes(client):
            self.assertEqual(response.status_code, 404)
        for kind in ('sessions', 'participants', 'actions', 'logs'):
            self.assertEqual(client.get(f'/api/combat/{kind}/').data['count'], 0, kind)
        self.assert_untouched()

    def test_owner_and_staff_have_access(self):
        for user in (self.owner, self.staff):
            client = self.client_for(user)
            for url in self.detail_urls():
                self.assertEqual(client.get(url).status_code, 200, url)
        response = self.client_for(self.owner).post(
            f'{self.participant_url}damage/', {'amount': 5}, format='json')
        self.assertEqual(response.status_code, 200)
        self.target.refresh_from_db()
        self.assertEqual(self.target.current_hp, 15)

    def test_participant_cannot_be_written_into_another_users_session(self):
        mine = self.make_session(self.other).participants.get()
        client = self.client_for(self.other)
        url = f'/api/combat/participants/{mine.pk}/'

        moved = client.patch(url, {'combat_session': self.session.pk}, format='json')
        self.assertEqual(moved.status_code, 400)
        grappled = client.patch(url, {'grappled_by': self.target.pk}, format='json')
        self.assertEqual(grappled.status_code, 400)
        created = client.post('/api/combat/participants/', {
            'combat_session': self.session.pk, 'participant_type': 'enemy',
            'initiative': 1, 'current_hp': 5, 'max_hp': 5, 'armor_class': 10,
        }, format='json')
        self.assertEqual(created.status_code, 400)
        self.assertIn('combat_session', created.data)

        self.assertEqual(self.session.participants.count(), 1)
        self.assertEqual(client.patch(url, {'current_hp': 7}, format='json').status_code, 200)

    def test_unowned_sessions_are_staff_only(self):
        url = f'/api/combat/sessions/{self.make_session(None).pk}/'
        self.assertEqual(self.client_for(self.other).get(url).status_code, 404)
        self.assertEqual(self.client_for(self.staff).get(url).status_code, 200)

    def test_practice_mode_session_belongs_to_creator(self):
        response = self.client_for(self.other).post(
            '/api/combat/sessions/practice_mode/', {'name': 'Spar'}, format='json')
        self.assertEqual(response.status_code, 201)
        session = CombatSession.objects.get(pk=response.data['session']['id'])
        self.assertEqual(session.created_by, self.other)

    def test_public_log_is_readable_by_other_users(self):
        self.log.is_public = True
        self.log.save()
        self.assertEqual(
            self.client_for(self.other).get(f'/api/combat/logs/{self.log.pk}/').status_code, 200)
