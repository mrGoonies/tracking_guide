from datetime import datetime, time, timedelta
from io import BytesIO, StringIO
import atexit
import shutil
import tempfile
import uuid
import zipfile
from unittest.mock import patch

from PIL import Image
from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook
from rest_framework.test import APIClient

from .forms import UpdateGuideStateForm
from .models import Client, DispatchGuide, GuideStage, GuideStagePhoto
from .photo_validation import (
    HEIC_CONVERSION_ERROR,
    INVALID_IMAGE_ERROR,
    MAX_PHOTO_SIZE,
    normalize_photos,
    validate_required_evidence,
)
from .views import _process_sheet
from .workflows import allowed_state_values, validate_state_transition


def _heic_upload(name='foto.heic', content_type='image/heic'):
    buffer = BytesIO()
    Image.new('RGB', (8, 8), 'white').save(buffer, format='HEIF')
    return SimpleUploadedFile(name, buffer.getvalue(), content_type)


TEST_MEDIA_ROOT = tempfile.mkdtemp(prefix='tracking-guide-tests-')
atexit.register(shutil.rmtree, TEST_MEDIA_ROOT, ignore_errors=True)

TEST_STORAGES = {
    'default': {
        'BACKEND': 'django.core.files.storage.FileSystemStorage',
    },
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage',
    },
}


class PhotoValidationTests(SimpleTestCase):
    def jpeg_file(self, name, content_type):
        buffer = BytesIO()
        Image.new('RGB', (2, 2), 'white').save(buffer, format='JPEG')
        return SimpleUploadedFile(name, buffer.getvalue(), content_type)

    def test_valid_jpeg_is_accepted_despite_unusual_content_type(self):
        guide = self.jpeg_file('guia.jpeg', 'image/jpg')
        evidence = self.jpeg_file('evidencia.jpeg', 'application/octet-stream')

        self.assertEqual(
            validate_required_evidence('entregada', [guide], [evidence]),
            {},
        )

    def test_invalid_content_is_rejected_despite_jpeg_content_type(self):
        invalid = SimpleUploadedFile('evidencia.jpeg', b'not-an-image', 'image/jpeg')

        errors = validate_required_evidence(
            'entregada', [self.jpeg_file('guia.jpeg', 'image/jpeg')], [invalid]
        )

        self.assertIn('no contiene una imagen válida', errors['fotos_evidencia'][0])

    def test_unsupported_image_format_is_still_rejected(self):
        buffer = BytesIO()
        Image.new('RGB', (2, 2), 'white').save(buffer, format='GIF')
        gif = SimpleUploadedFile('evidencia.gif', buffer.getvalue(), 'image/jpeg')

        errors = validate_required_evidence(
            'entregada', [self.jpeg_file('guia.jpeg', 'image/jpeg')], [gif]
        )

        self.assertIn(
            'debe ser una imagen JPG, PNG, WEBP o HEIC',
            errors['fotos_evidencia'][0],
        )

    def test_guide_and_evidence_allow_up_to_25_mb_each(self):
        guide = self.jpeg_file('guia.jpeg', 'image/jpeg')
        evidence = self.jpeg_file('evidencia.jpeg', 'image/jpeg')
        guide.size = MAX_PHOTO_SIZE
        evidence.size = MAX_PHOTO_SIZE

        self.assertEqual(
            validate_required_evidence('entregada', [guide], [evidence]),
            {},
        )

        guide.size += 1
        evidence.size += 1
        errors = validate_required_evidence('entregada', [guide], [evidence])
        self.assertIn('25 MB', errors['foto_guia'][0])
        self.assertIn('25 MB', errors['fotos_evidencia'][0])

    def test_heic_guide_and_evidence_are_accepted(self):
        self.assertEqual(
            validate_required_evidence(
                'entregada', [_heic_upload('guia.heic')], [_heic_upload()]
            ),
            {},
        )

    def test_normalize_photos_converts_heic_to_jpeg(self):
        normalized, errors = normalize_photos([_heic_upload('guia.heic')])

        self.assertEqual(errors, [])
        self.assertEqual(len(normalized), 1)
        self.assertTrue(normalized[0].name.endswith('.jpg'))
        self.assertEqual(normalized[0].content_type, 'image/jpeg')
        with Image.open(normalized[0]) as image:
            self.assertEqual(image.format, 'JPEG')

    def test_normalize_photo_keeps_jpeg_untouched(self):
        original = self.jpeg_file('guia.jpeg', 'image/jpeg')
        normalized, errors = normalize_photos([original])

        self.assertEqual(errors, [])
        self.assertIs(normalized[0], original)

    def test_corrupt_heic_returns_conversion_error(self):
        corrupt = SimpleUploadedFile('rota.heic', b'not-a-heic', 'image/heic')
        normalized, errors = normalize_photos([corrupt])

        self.assertEqual(normalized, [])
        self.assertEqual(errors, [HEIC_CONVERSION_ERROR])

    def test_corrupt_non_heic_returns_invalid_image_error(self):
        corrupt = SimpleUploadedFile('rota.jpg', b'not-an-image', 'image/jpeg')
        normalized, errors = normalize_photos([corrupt])

        self.assertEqual(normalized, [])
        self.assertEqual(errors, [INVALID_IMAGE_ERROR])


class GuideStateTransitionTests(TestCase):
    def setUp(self):
        group = Group.objects.create(name='Transportista')
        self.carrier = User.objects.create_user('carrier', password='secret')
        self.carrier.groups.add(group)
        self.other_carrier = User.objects.create_user('other', password='secret')
        self.other_carrier.groups.add(group)
        self.client_record = Client.objects.create(
            rut='1-9',
            nombre='Cliente de prueba',
            direccion_facturacion='Dirección de prueba',
        )
        self.guide = DispatchGuide.objects.create(
            numero_guia='G-1',
            cliente=self.client_record,
            direccion_entrega='Dirección de prueba',
            transportista=self.carrier,
            estado='entregada',
        )
        GuideStage.objects.create(guia=self.guide, estado='entregada')

    def test_carrier_cannot_close_guide_in_workflow(self):
        self.assertNotIn('cerrada', allowed_state_values(self.guide, self.carrier))
        valid, error = validate_state_transition(
            self.guide, 'cerrada', self.carrier
        )
        self.assertFalse(valid)
        self.assertIn('no pueden cerrar', error)

    def test_form_only_contains_valid_options_and_has_blank_default(self):
        self.guide.estado = 'asignada'
        self.guide.save(update_fields=['estado'])
        form = UpdateGuideStateForm(guide=self.guide, user=self.carrier)

        choices = list(form.fields['nuevo_estado'].choices)
        self.assertEqual(choices[0][0], '')
        self.assertEqual(
            [value for value, _label in choices[1:]],
            ['en_ruta', 'entregada', 'rechazada'],
        )
        self.assertNotIn('emitida', dict(choices))
        self.assertNotIn('cerrada', dict(choices))

    def test_carrier_cannot_update_another_carriers_guide(self):
        valid, _error = validate_state_transition(
            self.guide, 'cerrada', self.other_carrier
        )
        self.assertFalse(valid)

    def test_manipulated_web_post_does_not_close_or_create_stage(self):
        self.client.force_login(self.carrier)
        stage_count = self.guide.etapas.count()

        response = self.client.post(
            reverse('guide_detail', args=[self.guide.id]),
            {
                'operation_id': str(uuid.uuid4()),
                'nuevo_estado': 'cerrada',
                'notas': 'POST manipulado',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.guide.refresh_from_db()
        self.assertEqual(self.guide.estado, 'entregada')
        self.assertEqual(self.guide.etapas.count(), stage_count)
        self.assertIn('nuevo_estado', response.context['form'].errors)

    def test_manipulated_api_post_does_not_close_or_create_stage(self):
        api = APIClient()
        api.force_authenticate(self.carrier)
        stage_count = self.guide.etapas.count()

        response = api.post(
            reverse('api_update_estado', args=[self.guide.id]),
            {'estado': 'cerrada'},
            format='multipart',
        )

        self.assertEqual(response.status_code, 400)
        self.guide.refresh_from_db()
        self.assertEqual(self.guide.estado, 'entregada')
        self.assertEqual(self.guide.etapas.count(), stage_count)

    def test_manual_creation_with_carrier_starts_as_assigned(self):
        staff = User.objects.create_user(
            'staff', password='secret', is_staff=True
        )
        self.client.force_login(staff)

        response = self.client.post(reverse('create_guide'), {
            'numero_guia': 'G-ASSIGNED',
            'rut': self.client_record.rut,
            'transportista': self.carrier.id,
            'usa_direccion_facturacion': 'on',
        })

        self.assertEqual(response.status_code, 302)
        created = DispatchGuide.objects.get(numero_guia='G-ASSIGNED')
        self.assertEqual(created.transportista, self.carrier)
        self.assertEqual(created.estado, 'asignada')
        self.assertEqual(created.etapas.get().estado, 'asignada')

    def test_delivery_without_both_evidence_categories_does_not_change_state(self):
        self.guide.estado = 'en_ruta'
        self.guide.save(update_fields=['estado'])
        self.client.force_login(self.carrier)
        stage_count = self.guide.etapas.count()

        response = self.client.post(
            reverse('guide_detail', args=[self.guide.id]),
            {
                'operation_id': str(uuid.uuid4()),
                'nuevo_estado': 'entregada',
            },
        )

        self.assertEqual(response.status_code, 200)
        form = response.context['form']
        self.assertIn(
            'Falta la foto de la guía de despacho firmada.',
            form.errors['foto_guia'],
        )
        self.assertIn(
            'Falta al menos una foto como evidencia de la entrega.',
            form.errors['fotos_evidencia'],
        )
        self.guide.refresh_from_db()
        self.assertEqual(self.guide.estado, 'en_ruta')
        self.assertEqual(self.guide.etapas.count(), stage_count)

    def test_web_accepts_jpeg_evidence_with_nonstandard_content_type(self):
        self.guide.estado = 'en_ruta'
        self.guide.save(update_fields=['estado'])
        self.client.force_login(self.carrier)
        buffer = BytesIO()
        Image.new('RGB', (2, 2), 'white').save(buffer, format='JPEG')

        response = self.client.post(
            reverse('guide_detail', args=[self.guide.id]),
            {
                'operation_id': str(uuid.uuid4()),
                'nuevo_estado': 'entregada',
                'fotos_evidencia': SimpleUploadedFile(
                    'evidencia.jpeg', buffer.getvalue(), 'application/octet-stream'
                ),
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 422)
        self.assertIn('foto_guia', response.json()['errors'])
        self.assertNotIn('fotos_evidencia', response.json()['errors'])

    def test_rejection_with_only_guide_photo_explains_missing_rejection_evidence(self):
        self.guide.estado = 'en_ruta'
        self.guide.save(update_fields=['estado'])
        self.client.force_login(self.carrier)
        stage_count = self.guide.etapas.count()
        invalid_but_present_file = SimpleUploadedFile(
            'guia.jpg', b'not-used-because-evidence-is-missing', 'image/jpeg'
        )

        response = self.client.post(
            reverse('guide_detail', args=[self.guide.id]),
            {
                'operation_id': str(uuid.uuid4()),
                'nuevo_estado': 'rechazada',
                'foto_guia': invalid_but_present_file,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            'Falta al menos una foto como evidencia del rechazo.',
            response.context['form'].errors['fotos_evidencia'],
        )
        self.guide.refresh_from_db()
        self.assertEqual(self.guide.estado, 'en_ruta')
        self.assertEqual(self.guide.etapas.count(), stage_count)

    @patch('guides.views.send_coordinator_notification')
    @patch('guides.views.send_seller_notification')
    def test_retrying_same_operation_does_not_create_duplicate_stage(
        self, _send_seller, _send_coordinator
    ):
        self.guide.estado = 'asignada'
        self.guide.save(update_fields=['estado'])
        self.client.force_login(self.carrier)
        operation_id = str(uuid.uuid4())
        stage_count = self.guide.etapas.count()
        payload = {
            'operation_id': operation_id,
            'nuevo_estado': 'en_ruta',
            'notas': 'Inicio de ruta',
        }

        first = self.client.post(
            reverse('guide_detail', args=[self.guide.id]), payload
        )
        second = self.client.post(
            reverse('guide_detail', args=[self.guide.id]), payload
        )

        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.guide.refresh_from_db()
        self.assertEqual(self.guide.estado, 'en_ruta')
        self.assertEqual(self.guide.etapas.count(), stage_count + 1)
        self.assertEqual(
            self.guide.etapas.filter(operation_id=operation_id).count(), 1
        )
        _send_seller.assert_called_once()
        _send_coordinator.assert_called_once()

    def test_api_delivery_without_evidence_returns_errors_by_category(self):
        self.guide.estado = 'en_ruta'
        self.guide.save(update_fields=['estado'])
        api = APIClient()
        api.force_authenticate(self.carrier)
        stage_count = self.guide.etapas.count()

        response = api.post(
            reverse('api_update_estado', args=[self.guide.id]),
            {'estado': 'entregada'},
            format='multipart',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('foto_guia', response.data['campos'])
        self.assertIn('fotos_evidencia', response.data['campos'])
        self.guide.refresh_from_db()
        self.assertEqual(self.guide.estado, 'en_ruta')
        self.assertEqual(self.guide.etapas.count(), stage_count)


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT, STORAGES=TEST_STORAGES)
class HeicPhotoFlowTests(TestCase):
    def setUp(self):
        group = Group.objects.create(name='Transportista')
        self.carrier = User.objects.create_user('carrier-heic', password='secret')
        self.carrier.groups.add(group)
        self.client_record = Client.objects.create(
            rut='2-7',
            nombre='Cliente HEIC',
            direccion_facturacion='Dirección de prueba',
        )
        self.guide = DispatchGuide.objects.create(
            numero_guia='G-HEIC',
            cliente=self.client_record,
            direccion_entrega='Dirección de prueba',
            transportista=self.carrier,
            estado='en_ruta',
        )
        GuideStage.objects.create(guia=self.guide, estado='en_ruta')

    @patch(
        'guides.views.generate_guide_pdf_backup',
        return_value=(b'%PDF-1.4', None),
    )
    @patch('guides.views.send_coordinator_notification')
    @patch('guides.views.send_seller_notification')
    def test_web_heic_upload_is_stored_as_jpeg(
        self, _send_seller, _send_coordinator, _pdf_backup
    ):
        self.client.force_login(self.carrier)

        response = self.client.post(
            reverse('guide_detail', args=[self.guide.id]),
            {
                'operation_id': str(uuid.uuid4()),
                'nuevo_estado': 'entregada',
                'foto_guia': _heic_upload('guia.heic'),
                'fotos_evidencia': _heic_upload('evidencia.heic'),
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['ok'])
        self.guide.refresh_from_db()
        self.assertEqual(self.guide.estado, 'entregada')

        stage = self.guide.etapas.get(estado='entregada')
        guide_photo = stage.fotos.get(categoria='guia')
        evidence_photo = stage.fotos.get(categoria='cliente')
        self.assertTrue(guide_photo.foto.name.endswith('.jpg'))
        self.assertTrue(evidence_photo.foto.name.endswith('.jpg'))

    @patch(
        'guides.views.generate_guide_pdf_backup',
        return_value=(b'%PDF-1.4', None),
    )
    @patch('guides.views.send_coordinator_notification')
    @patch('guides.views.send_seller_notification')
    def test_web_corrupt_heic_returns_field_error(
        self, _send_seller, _send_coordinator, _pdf_backup
    ):
        self.client.force_login(self.carrier)

        response = self.client.post(
            reverse('guide_detail', args=[self.guide.id]),
            {
                'operation_id': str(uuid.uuid4()),
                'nuevo_estado': 'entregada',
                'foto_guia': SimpleUploadedFile(
                    'guia.heic', b'not-a-heic', 'image/heic'
                ),
                'fotos_evidencia': _heic_upload('evidencia.heic'),
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 422)
        self.assertIn('foto_guia', response.json()['errors'])
        self.guide.refresh_from_db()
        self.assertEqual(self.guide.estado, 'en_ruta')

    @patch(
        'guides.api.views.generate_guide_pdf_backup',
        return_value=(b'%PDF-1.4', None),
    )
    @patch('guides.api.views.send_coordinator_notification')
    @patch('guides.api.views.send_seller_notification')
    def test_api_heic_upload_is_stored_as_jpeg(
        self, _send_seller, _send_coordinator, _pdf_backup
    ):
        api = APIClient()
        api.force_authenticate(self.carrier)

        response = api.post(
            reverse('api_update_estado', args=[self.guide.id]),
            {
                'estado': 'entregada',
                'foto_guia': _heic_upload('guia.heic'),
                'fotos_evidencia': _heic_upload('evidencia.heic'),
            },
            format='multipart',
        )

        self.assertEqual(response.status_code, 200)
        self.guide.refresh_from_db()
        self.assertEqual(self.guide.estado, 'entregada')

        stage = self.guide.etapas.get(estado='entregada')
        guide_photo = stage.fotos.get(categoria='guia')
        evidence_photo = stage.fotos.get(categoria='cliente')
        self.assertTrue(guide_photo.foto.name.endswith('.jpg'))
        self.assertTrue(evidence_photo.foto.name.endswith('.jpg'))


class ResumenSemanalTests(TestCase):
    COMMAND = 'guides.management.commands.enviar_resumen_semanal_transportistas'

    def setUp(self):
        self.carrier = User.objects.create_user('chofer', first_name='Juan')
        self.customer = Client.objects.create(
            rut='11111111-1', nombre='Cliente', direccion_facturacion='Calle 1'
        )
        hoy = timezone.localdate()
        lunes_pasado = hoy - timedelta(days=hoy.weekday() + 7)
        self.semana_pasada = timezone.make_aware(
            datetime.combine(lunes_pasado + timedelta(days=2), time(12))
        )

    def crear_guia(self, numero, resultado, fecha):
        """Guía con su etapa final y foto firmada, fechada en ``fecha``."""
        guide = DispatchGuide.objects.create(
            numero_guia=numero, cliente=self.customer,
            direccion_entrega='Calle 1', transportista=self.carrier,
            estado=resultado,
        )
        stage = GuideStage.objects.create(guia=guide, estado=resultado)
        GuideStagePhoto.objects.create(
            etapa=stage, foto='firmada.jpg', categoria='guia',
            pdf_backup=f'https://example.com/{numero}.pdf',
        )
        # auto_now_add ignora valores explícitos: se fechan con update().
        DispatchGuide.objects.filter(pk=guide.pk).update(fecha_creacion=fecha)
        GuideStage.objects.filter(pk=stage.pk).update(timestamp=fecha)
        return guide

    def ejecutar_resumen(self):
        with (
            patch(f'{self.COMMAND}._fetch_bytes', return_value=b'%PDF'),
            patch(
                f'{self.COMMAND}.send_weekly_transportista_summary',
                return_value=True,
            ) as send,
        ):
            call_command('enviar_resumen_semanal_transportistas', stdout=StringIO())
        return send

    def test_includes_delivered_guides_already_closed_by_cron(self):
        guide = self.crear_guia('100', 'entregada', self.semana_pasada)
        call_command('cerrar_guias_vencidas', stdout=StringIO())
        guide.refresh_from_db()
        self.assertEqual(guide.estado, 'cerrada')

        send = self.ejecutar_resumen()

        send.assert_called_once()
        self.assertEqual(
            send.call_args.kwargs['resumen'],
            [{'transportista': 'Juan', 'cantidad': 1, 'sin_pdf': []}],
        )
        with zipfile.ZipFile(BytesIO(send.call_args.args[0])) as zf:
            self.assertEqual(zf.namelist(), ['Juan/100.pdf'])

    def test_includes_delivered_guides_not_closed_yet(self):
        self.crear_guia('101', 'entregada', self.semana_pasada)

        send = self.ejecutar_resumen()

        self.assertEqual(send.call_args.kwargs['resumen'][0]['cantidad'], 1)

    def test_excludes_closed_rejections_and_other_weeks(self):
        self.crear_guia('102', 'rechazada', self.semana_pasada)
        self.crear_guia('103', 'entregada', self.semana_pasada - timedelta(days=7))
        call_command('cerrar_guias_vencidas', stdout=StringIO())
        self.crear_guia('104', 'entregada', timezone.now())

        self.ejecutar_resumen().assert_not_called()


class ImportacionExcelTests(TestCase):
    def importar(self, cantidad):
        Client.objects.create(
            rut='11111111-1', nombre='Cliente', direccion_facturacion='Calle 1'
        )
        ws = Workbook().active
        ws.append(['GUIA', 'RUT_CLIENTE'])
        for numero in range(cantidad):
            ws.append([f'G{numero}', '11111111-1'])
        result, error = _process_sheet(ws, omitir_cr=True, actualizar=False)
        self.assertIsNone(error)
        return result

    def assert_conteo(self, cantidad):
        result = self.importar(cantidad)
        self.assertEqual(result['creadas'], cantidad)
        self.assertEqual(result['total'], cantidad)
        self.assertEqual(DispatchGuide.objects.count(), cantidad)
        self.assertEqual(GuideStage.objects.count(), cantidad)

    def test_count_with_single_partial_batch(self):
        self.assert_conteo(5)

    def test_count_with_exact_batch(self):
        self.assert_conteo(100)

    def test_count_accumulates_across_batches(self):
        self.assert_conteo(205)
