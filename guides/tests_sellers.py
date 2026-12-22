import re
import uuid
from datetime import timedelta
from importlib import import_module
from io import StringIO
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth.models import Group, User
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook

from . import sellers
from .admin import SellerAdminForm
from .models import Client, DispatchGuide, GuideStage, GuideStagePhoto, Seller, SellerAlias, SellerLoginCode
from .views import _process_sheet


class SellerBase(TestCase):
    def setUp(self):
        self.customer = Client.objects.create(
            rut='1-9', nombre='Cliente Uno', direccion_facturacion='Calle 1'
        )
        self.ana = self.seller('Ana Pérez', 'ana@irritec.com')
        self.beto = self.seller('Beto Soto', 'beto@irritec.com')
        self.caro = self.seller('Caro Díaz', 'caro@irritec.com')
        self.asistente = self.seller('Dani Ruiz', 'dani@irritec.com', tipo='asistente')
        self.asistente.vendedores_asociados.set([self.ana, self.beto])

    def seller(self, nombre, email, **kwargs):
        return Seller.objects.create(nombre=nombre, email=email, **kwargs)

    def guide(self, numero, vendedor, nv=None, estado='emitida', **kwargs):
        guide = DispatchGuide.objects.create(
            numero_guia=numero, nv=nv, cliente=self.customer, vendedor=vendedor,
            direccion_entrega='Calle 1', estado=estado, **kwargs,
        )
        GuideStage.objects.create(guia=guide, estado=estado)
        return guide

    def ask_code(self, email, client=None, **extra):
        """Pide un código por la web; devuelve el código enviado o None."""
        with patch('guides.sellers._send_in_background') as send:
            response = (client or self.client).post(
                reverse('seller_login'), {'email': email}, **extra
            )
        self.last_response = response
        return send.call_args.args[2] if send.called else None

    def enter_code(self, codigo, client=None):
        return (client or self.client).post(reverse('seller_verify'), {'codigo': codigo})

    def sign_in(self, seller):
        self.client.logout()
        response = self.enter_code(self.ask_code(seller.email))
        self.assertRedirects(response, reverse('seller_guides'))

    def listed(self, **params):
        response = self.client.get(reverse('seller_guides'), params)
        self.assertEqual(response.status_code, 200)
        return [g.numero_guia for g in response.context['page']]


class SellerLoginTests(SellerBase):
    def assert_rejected(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Código incorrecto o vencido')
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_first_login_creates_unprivileged_user_without_password(self):
        self.sign_in(self.ana)
        self.ana.refresh_from_db()
        user = self.ana.user
        self.assertFalse(user.has_usable_password())
        self.assertFalse(user.is_staff or user.is_superuser)
        self.assertEqual([g.name for g in user.groups.all()], ['Vendedor'])
        self.sign_in(self.ana)
        self.assertEqual(User.objects.count(), 1)

    def test_email_is_case_insensitive(self):
        self.assertIsNotNone(self.ask_code('  ANA@Irritec.com '))

    def test_session_lasts_30_days(self):
        self.sign_in(self.ana)
        restante = self.client.session.get_expiry_date() - timezone.now()
        self.assertAlmostEqual(restante / timedelta(days=30), 1, places=2)

    def test_foreign_domains_are_rejected(self):
        for email in ('ana@gmail.com', 'ana@irritec.com.otro.cl', 'ana@xirritec.com',
                      'ana@sub.irritec.com'):
            with self.subTest(email):
                Seller.objects.filter(pk=self.ana.pk).update(email=email)
                self.assertIsNone(self.ask_code(email))
                self.assertContains(self.last_response, 'Usa tu correo @irritec.com.')

    def test_unknown_email_gets_same_response(self):
        self.ask_code('ana@irritec.com')
        known = self.last_response
        known_page = self.client.get(reverse('seller_verify')).content.decode()
        self.assertIsNone(self.ask_code('nadie@irritec.com'))
        self.assertEqual(self.last_response.status_code, known.status_code)
        self.assertEqual(self.last_response.url, known.url)
        page = self.client.get(reverse('seller_verify')).content.decode()
        clean = lambda html: re.sub(r'value="[^"]+"', '', html)
        self.assertEqual(clean(page).replace('nadie@', 'ana@'), clean(known_page))
        self.assert_rejected(self.enter_code('123456'))

    def test_expired_code(self):
        codigo = self.ask_code(self.ana.email)
        SellerLoginCode.objects.update(vence=timezone.now() - timedelta(seconds=1))
        self.assert_rejected(self.enter_code(codigo))

    def test_code_is_single_use(self):
        codigo = self.ask_code(self.ana.email)
        token = SellerLoginCode.objects.get().token
        self.assertEqual(sellers.verify_login_code(token, codigo), self.ana)
        self.assertIsNone(sellers.verify_login_code(token, codigo))

    def test_correct_code_fails_after_five_wrong_attempts(self):
        codigo = self.ask_code(self.ana.email)
        wrong = '000000' if codigo != '000000' else '111111'
        for _ in range(5):
            self.assert_rejected(self.enter_code(wrong))
        self.assert_rejected(self.enter_code(codigo))

    def test_correct_code_works_after_four_wrong_attempts(self):
        codigo = self.ask_code(self.ana.email)
        wrong = '000000' if codigo != '000000' else '111111'
        for _ in range(4):
            self.enter_code(wrong)
        self.assertRedirects(self.enter_code(codigo), reverse('seller_guides'))

    def test_code_only_works_in_browser_that_requested_it(self):
        codigo = self.ask_code(self.ana.email)
        other = self.client_class()
        self.ask_code(self.ana.email, client=other)
        response = self.enter_code(codigo, client=other)
        self.assertContains(response, 'Código incorrecto o vencido')

    def test_code_is_stored_hashed(self):
        codigo = self.ask_code(self.ana.email)
        intento = SellerLoginCode.objects.get()
        self.assertEqual(
            intento.codigo_hash, sellers._hash_code(intento.token, codigo))
        self.assertNotEqual(intento.codigo_hash, codigo)

    def test_limits_per_person(self):
        sent = [self.ask_code(self.ana.email) for _ in range(6)]
        self.assertEqual([bool(c) for c in sent], [True] * 5 + [False])
        SellerLoginCode.objects.update(creado=timezone.now() - timedelta(hours=2))
        sent = [self.ask_code(self.ana.email) for _ in range(6)]
        self.assertEqual(sum(map(bool, sent)), 5)
        SellerLoginCode.objects.update(creado=timezone.now() - timedelta(hours=2))
        self.assertIsNone(self.ask_code(self.ana.email))

    def test_limit_per_ip(self):
        with patch('guides.sellers.MAX_CODIGOS_IP_HORA', 1):
            first = self.ask_code(self.ana.email, HTTP_X_FORWARDED_FOR='8.8.8.8, 10.0.0.1')
            same = self.ask_code(self.beto.email, HTTP_X_FORWARDED_FOR='8.8.8.8')
            other = self.ask_code(self.beto.email, HTTP_X_FORWARDED_FOR='9.9.9.9')
        self.assertEqual([bool(first), bool(same), bool(other)], [True, False, True])

    def test_inactive_seller_gets_no_code(self):
        Seller.objects.filter(pk=self.ana.pk).update(activo=False)
        self.assertIsNone(self.ask_code(self.ana.email))

    def test_seller_deactivated_after_requesting_code(self):
        codigo = self.ask_code(self.ana.email)
        Seller.objects.filter(pk=self.ana.pk).update(activo=False)
        self.assert_rejected(self.enter_code(codigo))

    def test_privileged_accounts_cannot_use_code(self):
        for kwargs, group in (({'is_staff': True}, None), ({'is_superuser': True}, None),
                              ({'is_active': False}, None),
                              ({}, 'Coordinador'), ({}, 'Transportista')):
            with self.subTest(kwargs=kwargs, group=group):
                user = User.objects.create_user(uuid.uuid4().hex, **kwargs)
                if group:
                    user.groups.add(Group.objects.get_or_create(name=group)[0])
                self.ana.user = user
                self.ana.save()
                self.assertIsNone(self.ask_code(self.ana.email))

    def test_existing_account_is_never_taken_over(self):
        boss = User.objects.create_user(
            f'vendedor-{self.ana.pk}', email=self.ana.email, is_staff=True
        )
        self.sign_in(self.ana)
        self.ana.refresh_from_db()
        self.assertNotEqual(self.ana.user, boss)

    def test_deactivation_and_email_change_cut_open_sessions(self):
        for change in ({'activo': False}, {'email': 'nueva@irritec.com'}, {'user': None}):
            with self.subTest(change):
                Seller.objects.filter(pk=self.ana.pk).update(
                    activo=True, email='ana@irritec.com')
                SellerLoginCode.objects.all().delete()
                self.ana.refresh_from_db()
                self.sign_in(self.ana)
                Seller.objects.filter(pk=self.ana.pk).update(**change)
                self.assertRedirects(
                    self.client.get(reverse('seller_guides')), reverse('seller_login'))
                self.assertNotIn('_auth_user_id', self.client.session)

    def test_email_is_sent_and_never_logged_in_production(self):
        with self.settings(DEBUG=False, MANDRILL_API_KEY=''):
            with self.assertLogs('guides.services', 'ERROR') as logs:
                self.assertFalse(
                    sellers.send_seller_login_code('a@irritec.com', 'Ana', '482913', 10))
        self.assertNotIn('482913', ''.join(logs.output))
        with patch('guides.services._get_mandrill_client') as client:
            client.return_value.messages.send.return_value = [{'status': 'sent'}]
            self.assertTrue(
                sellers.send_seller_login_code('a@irritec.com', '<b>Ana', '482913', 10))
        message = client.return_value.messages.send.call_args.args[0]['message']
        self.assertEqual(message['to'][0]['email'], 'a@irritec.com')
        self.assertIn('482913', message['html'])
        self.assertIn('&lt;b&gt;Ana', message['html'])


class SellerAccessTests(SellerBase):
    def setUp(self):
        super().setUp()
        self.g_ana = self.guide('100', self.ana, nv='NV-1')
        self.g_beto = self.guide('200', self.beto, nv='NV-2')
        self.g_caro = self.guide('300', self.caro, nv='NV-3')
        self.g_asist = self.guide('400', self.asistente, nv='NV-1')
        self.g_none = self.guide('500', None, nv='NV-1')

    def assert_sees(self, seller, *expected):
        self.sign_in(seller)
        self.assertCountEqual(self.listed(), [g.numero_guia for g in expected])
        for guide in DispatchGuide.objects.all():
            status = self.client.get(
                reverse('seller_guide_detail', args=[guide.pk])).status_code
            self.assertEqual(status, 200 if guide in expected else 404, guide)

    def test_seller_sees_own_and_assistant_guides_without_chaining(self):
        self.assert_sees(self.ana, self.g_ana, self.g_asist)
        self.assert_sees(self.beto, self.g_beto, self.g_asist)
        self.assert_sees(self.caro, self.g_caro)

    def test_assistant_sees_all_associated_sellers(self):
        self.assert_sees(self.asistente, self.g_ana, self.g_beto, self.g_asist)

    def test_removing_association_removes_access(self):
        self.asistente.vendedores_asociados.remove(self.ana)
        self.assert_sees(self.asistente, self.g_beto, self.g_asist)
        self.assert_sees(self.ana, self.g_ana)

    def test_associations_are_ignored_if_type_changes(self):
        Seller.objects.filter(pk=self.asistente.pk).update(tipo='vendedor')
        self.asistente.refresh_from_db()
        self.assert_sees(self.asistente, self.g_asist)
        self.assert_sees(self.ana, self.g_ana)

    def test_portal_is_read_only(self):
        self.sign_in(self.ana)
        for url in (reverse('seller_guides'),
                    reverse('seller_guide_detail', args=[self.g_ana.pk])):
            self.assertEqual(
                self.client.post(url, {'nuevo_estado': 'en_ruta'}).status_code, 405)
        self.client.post(reverse('guide_detail', args=[self.g_ana.pk]), {
            'nuevo_estado': 'en_ruta', 'operation_id': uuid.uuid4()})
        self.g_ana.refresh_from_db()
        self.assertEqual(self.g_ana.estado, 'emitida')

    def test_management_views_send_seller_back_to_portal(self):
        self.sign_in(self.ana)
        pk = self.g_ana.pk
        for name, args in (
            ('hub', []), ('dashboard', []), ('guide_list', []), ('closed_guides', []),
            ('create_guide', []), ('export_route_planning', []), ('transportista_guides', []),
            ('transportista_report', []), ('import_clients', []), ('import_guides_excel', []),
            ('bulk_assign_guides', []), ('link_sellers', []), ('search_client', []), ('guide_detail', [pk]),
            ('update_guide_address', [pk]), ('confirm_delete_guide', [pk]), ('delete_guide', [pk]),
            ('home', []), ('login', []), ('seller_login', []), ('seller_verify', []),
            ('no_access', []),
        ):
            for method in (self.client.get, self.client.post):
                with self.subTest(name=name, method=method.__name__):
                    self.assertRedirects(
                        method(reverse(name, args=args)), reverse('seller_guides'),
                        fetch_redirect_response=False)
        self.assertTrue(DispatchGuide.objects.filter(pk=pk).exists())

    def test_every_role_lands_without_redirect_loops(self):
        def user(name, group=None, **kwargs):
            u = User.objects.create_user(name, **kwargs)
            if group:
                u.groups.add(Group.objects.get_or_create(name=group)[0])
            return u
        for u, destino, status in (
            (user('admin', is_staff=True), 'hub', 200),
            (user('coord', 'Coordinador'), 'hub', 200),
            (user('chofer', 'Transportista'), 'transportista_guides', 200),
            (user('sinrol'), 'no_access', 403),
        ):
            for start in ('home', 'login', 'hub', 'transportista_guides', 'seller_login'):
                with self.subTest(user=u.username, start=start):
                    self.client.force_login(u)
                    response = self.client.get(reverse(start), follow=True)
                    self.assertEqual(response.status_code, status)
            self.assertRedirects(
                self.client.get(reverse('seller_guides')), reverse(destino),
                target_status_code=status)

    def test_group_without_linked_seller_is_signed_out(self):
        user = User.objects.create_user('suelto')
        user.groups.add(Group.objects.get_or_create(name='Vendedor')[0])
        self.client.force_login(user)
        response = self.client.get(reverse('home'), follow=True)
        self.assertEqual(response.redirect_chain[-1][0], reverse('seller_login'))

    def test_anonymous_and_logout_go_to_seller_login(self):
        self.assertRedirects(
            self.client.get(reverse('seller_guides')), reverse('seller_login'))
        self.sign_in(self.ana)
        self.assertRedirects(self.client.get(reverse('logout')), reverse('seller_login'))


class SellerListTests(SellerBase):
    def close(self, guide, resultado):
        GuideStage.objects.create(guia=guide, estado=resultado)
        GuideStage.objects.create(guia=guide, estado='cerrada')
        DispatchGuide.objects.filter(pk=guide.pk).update(estado='cerrada')

    def test_search_by_guide_or_nv_covers_history_and_only_own(self):
        self.guide('1001', self.ana, nv='7788')
        done = self.guide('1002', self.ana, nv='7788')
        self.close(done, 'entregada')
        self.guide('1003', self.caro, nv='7788')
        self.guide('7788', self.ana, nv='5')
        self.guide('77889', self.ana, nv='6')
        self.sign_in(self.ana)
        self.assertCountEqual(self.listed(q='1002'), ['1002'])
        found = self.listed(q='7788')
        self.assertCountEqual(found, ['1001', '1002', '7788', '77889'])
        self.assertEqual(found[-1], '77889')
        self.assertEqual(self.listed(q='1003'), [])

    def test_closed_guides_show_and_filter_by_outcome(self):
        ok, bad = self.guide('1', self.ana), self.guide('2', self.ana)
        self.close(ok, 'entregada')
        self.close(bad, 'rechazada')
        self.guide('3', self.ana, estado='cerrada')
        self.guide('4', self.ana, estado='en_ruta')
        self.sign_in(self.ana)
        self.assertEqual(self.listed(), ['4'])
        self.assertEqual(self.listed(filtro='entregadas'), ['1'])
        self.assertEqual(self.listed(filtro='rechazadas'), ['2'])
        self.assertCountEqual(self.listed(filtro='todas'), ['1', '2', '3', '4'])
        self.assertEqual(self.listed(filtro='todas', estado='entregada'), ['1'])
        self.assertEqual(self.listed(filtro='inventado'), ['4'])
        self.assertContains(
            self.client.get(reverse('seller_guide_detail', args=[ok.pk])),
            'badge-entregada')

    def test_reentered_guide_does_not_show_old_rejection(self):
        guide = self.guide('1', self.ana, estado='asignada')
        GuideStage.objects.create(guia=guide, estado='rechazada')
        self.sign_in(self.ana)
        page = self.client.get(reverse('seller_guides')).context['page']
        self.assertEqual(page[0].estado_visible, 'asignada')
        self.assertIsNone(page[0].resultado_fecha)

    def test_filter_by_issuer_ignores_foreign_and_invalid_values(self):
        self.guide('1', self.ana)
        self.guide('2', self.asistente)
        self.guide('3', self.caro)
        self.sign_in(self.ana)
        self.assertEqual(self.listed(emisor=self.asistente.pk), ['2'])
        for value in (self.caro.pk, 'x', "1' OR 1=1"):
            self.assertCountEqual(self.listed(emisor=value, estado='x', page='x'), ['1', '2'])

    def test_pagination_keeps_filters_and_query_count_is_constant(self):
        for i in range(25):
            self.guide(f'P{i}', self.ana, nv='99')
        self.sign_in(self.ana)
        self.assertEqual(len(self.listed(q='99')), 20)
        self.assertEqual(len(self.listed(q='99', page=2)), 5)
        self.assertContains(
            self.client.get(reverse('seller_guides'), {'q': '99', 'estado': 'emitida'}),
            'q=99&amp;estado=emitida&amp;page=2')
        with self.assertNumQueries(9):
            self.client.get(reverse('seller_guides'))

    def finish(self, guide, estado, pdf=None, obs=None):
        stage = GuideStage.objects.create(guia=guide, estado=estado, observaciones=obs)
        GuideStagePhoto.objects.create(
            etapa=stage, foto='f.jpg', categoria='guia', pdf_backup=pdf)
        DispatchGuide.objects.filter(pk=guide.pk).update(estado=estado)

    def test_finished_guides_show_pdf_and_rejection_reason_in_list(self):
        # Rechazada, reingresada y luego entregada: vale solo el último resultado.
        guide = self.guide('1', self.ana)
        self.finish(guide, 'rechazada', 'https://example.com/rechazo.pdf', 'Cliente ausente')
        self.sign_in(self.ana)
        response = self.client.get(reverse('seller_guides'), {'filtro': 'rechazadas'})
        self.assertContains(response, 'https://example.com/rechazo.pdf')
        self.assertContains(response, 'Motivo: Cliente ausente')
        self.finish(guide, 'entregada', 'https://example.com/entrega.pdf')
        response = self.client.get(reverse('seller_guides'), {'filtro': 'entregadas'})
        self.assertContains(response, 'https://example.com/entrega.pdf')
        self.assertNotContains(response, 'rechazo.pdf')
        self.assertNotContains(response, 'Cliente ausente')

    def test_list_never_shows_outdated_pdf(self):
        guide = self.guide('1', self.ana)
        self.finish(guide, 'rechazada', 'https://example.com/viejo.pdf', 'Cliente ausente')
        self.finish(guide, 'entregada')
        self.sign_in(self.ana)
        self.assertNotContains(
            self.client.get(reverse('seller_guides'), {'filtro': 'entregadas'}), 'viejo.pdf')
        DispatchGuide.objects.filter(pk=guide.pk).update(estado='asignada')
        self.assertNotContains(self.client.get(reverse('seller_guides')), '.pdf')

    def test_detail_shows_photos_and_signed_pdf(self):
        guide = self.guide('1', self.ana, estado='entregada')
        GuideStagePhoto.objects.create(
            etapa=guide.etapas.get(), foto='firmada.jpg', categoria='guia',
            pdf_backup='https://example.com/firmada.pdf')
        self.sign_in(self.ana)
        response = self.client.get(reverse('seller_guide_detail', args=[guide.pk]))
        self.assertContains(response, 'firmada.jpg')
        self.assertContains(response, 'https://example.com/firmada.pdf')
        self.assertNotContains(response, '<form')


class SellerDataTests(SellerBase):
    def import_rows(self, *rows, actualizar=False):
        ws = Workbook().active
        ws.append(['GUIA', 'RUT_CLIENTE', 'CREADO_POR'])
        for row in rows:
            ws.append(row)
        result, error = _process_sheet(ws, omitir_cr=True, actualizar=actualizar)
        self.assertIsNone(error)
        return result

    def test_import_recognizes_flexible_names(self):
        benja = self.seller('Benjamín Rojas Soto', 'brojas@irritec.com')
        ventas4 = self.seller('Elena Vidal', 'ventas4@irritec.com')
        vchile = self.seller('Víctor Muñoz', 'vmunoz@irritec.com')
        SellerAlias.objects.create(seller=vchile, nombre='VChile')
        expected = {
            '  ANA   perez ': self.ana, 'Ana': self.ana, 'Benjamin': benja,
            'rojas, benjamin': benja, 'Benjamin Andres Rojas Soto': benja,
            'ventas4.': ventas4, 'vchile': vchile,
            'ventas3.': None, 'Benja': None, 'An': None, '...': None, 'Ana Soto': None,
        }
        index = sellers.SellerIndex()
        for name, seller in expected.items():
            with self.subTest(name):
                self.assertEqual(index.match(name), seller)

    def test_partial_word_never_matches_another_person(self):
        Seller.objects.all().delete()
        self.seller('Mariana Lagos', 'm@irritec.com')
        self.assertIsNone(sellers.SellerIndex().match('Ana'))

    def test_ambiguous_or_inactive_names_are_not_linked(self):
        self.seller('Ana Lagos', 'alagos@irritec.com', activo=False)
        index = sellers.SellerIndex()
        self.assertIsNone(index.match('Ana'))
        self.assertIsNone(index.match('Ana Lagos'))
        self.assertEqual(index.match('Ana Pérez'), self.ana)

    def test_assigning_names_links_guides_and_is_remembered(self):
        result = self.import_rows(
            ['1', '1-9', 'ventas4.'], ['2', '1-9', 'ventas4.'], ['3', '1-9', 'ventas3.'])
        self.assertEqual(result['vendedores_sin_vincular'], ['ventas3.', 'ventas4.'])
        boss = User.objects.create_user('jefe')
        boss.groups.add(Group.objects.get_or_create(name='Coordinador')[0])
        self.client.force_login(boss)
        url = reverse('link_sellers')
        self.assertContains(self.client.get(url), 'ventas4.')
        response = self.client.post(url, {
            'nombre': ['ventas4.', 'ventas3.', 'inventado'],
            'seller': [self.beto.pk, '', self.beto.pk]}, follow=True)
        self.assertContains(response, '1 nombre(s) asignado(s) y 2 guía(s)')
        self.assertEqual(DispatchGuide.objects.filter(vendedor=self.beto).count(), 2)
        self.assertEqual(SellerAlias.objects.get().seller, self.beto)
        result = self.import_rows(['4', '1-9', 'VENTAS4'])
        self.assertEqual(result['vendedores_sin_vincular'], [])
        self.assertEqual(DispatchGuide.objects.get(numero_guia='4').vendedor, self.beto)

    def test_alias_cannot_belong_to_two_people(self):
        SellerAlias.objects.create(seller=self.ana, nombre='ventas4.')
        with self.assertRaisesMessage(ValidationError, 'ya pertenece a Ana Pérez'):
            SellerAlias(seller=self.beto, nombre='Ventas4').full_clean()

    def test_import_does_not_guess_between_equivalent_names(self):
        self.seller('Ana Perez', 'ana2@irritec.com')
        self.import_rows(['1', '1-9', 'Ana Pérez'])
        self.assertIsNone(DispatchGuide.objects.get().vendedor)

    def test_update_replaces_link_and_name_together(self):
        self.guide('1', self.ana)
        self.guide('2', None, vendedor_nombre='Otro')
        self.guide('3', self.ana)
        self.import_rows(['1', '1-9', 'Desconocido'], ['2', '1-9', 'Ana Pérez'],
                         ['3', '1-9', None], actualizar=True)
        rows = DispatchGuide.objects.order_by('numero_guia').values_list(
            'vendedor', 'vendedor_nombre')
        self.assertEqual(list(rows), [
            (None, 'Desconocido'), (self.ana.pk, None), (self.ana.pk, None)])

    def test_unlinked_command_reports_and_links(self):
        self.guide('1', None, vendedor_nombre='ANA PEREZ')
        self.guide('2', None, vendedor_nombre='Fantasma')
        out = StringIO()
        call_command('vendedores_sin_vincular', stdout=out)
        self.assertIn('ANA PEREZ: 1', out.getvalue())
        self.assertIn('Fantasma: 1 guía(s), sin coincidencia', out.getvalue())
        self.assertFalse(DispatchGuide.objects.filter(vendedor=self.ana).exists())
        call_command('vendedores_sin_vincular', '--vincular', stdout=StringIO())
        self.assertEqual(DispatchGuide.objects.get(vendedor=self.ana).numero_guia, '1')

    def test_email_is_normalized_and_unique(self):
        self.assertEqual(self.seller('X', ' X@Irritec.COM ').email, 'x@irritec.com')
        self.seller('Sin 1', '')
        self.assertIsNone(self.seller('Sin 2', '').email)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.seller('Y', 'X@irritec.com')

    def test_migration_explains_duplicate_emails(self):
        migration = import_module('guides.migrations.0017_seller_email_unico')
        with patch.object(Seller.objects, 'all', return_value=[
            Seller(nombre='Uno', email='z@irritec.com'),
            Seller(nombre='Dos', email='z@irritec.com'),
        ]):
            with self.assertRaisesMessage(RuntimeError, 'z@irritec.com: Uno, Dos'):
                migration.normalizar_correos(apps, None)

    def test_admin_form_rejects_associations_on_sellers_and_duplicate_email(self):
        data = {'nombre': 'Nuevo', 'email': 'ANA@irritec.com', 'tipo': 'vendedor',
                'activo': True, 'vendedores_asociados': [self.ana.pk]}
        form = SellerAdminForm(data)
        self.assertIn('vendedores_asociados', form.errors)
        self.assertIn('Ya existe un vendedor', str(form.errors))
        form = SellerAdminForm({**data, 'tipo': 'asistente', 'email': ''})
        self.assertTrue(form.is_valid(), form.errors)
