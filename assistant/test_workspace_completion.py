import json
from unittest.mock import patch

from google.genai import types

from notifications.models import Notification
from quotations.models import Quotation
from quotations.tests import QuotationFixture

from .agent import resolve_pending, run_turn
from .gemini_tools import declarations, provider_result
from .models import ToolConfirmation
from .test_agent import model_reply, tool_call
from .tools import TOOLS, confirm_tool, execute_tool


class WorkspaceAssistantTests(QuotationFixture):
    def confirm(self, response):
        self.assertEqual(response['code'], 'confirmation_required', response)
        grant = response['confirmation']
        result = confirm_tool(self.owner, grant['id'], grant['operation'], approved=True)
        self.assertEqual(result['code'], 'ok', result)
        return result

    def run_tool(self, name, data=None):
        return execute_tool(self.owner, name, data or {})

    def test_new_tools_schema_and_whole_quote_workflow(self):
        specs = list(declarations())
        self.assertEqual((len(TOOLS), len(specs)), (79, 79))
        self.assertFalse({'approve_quotation', 'reject_quotation', 'record_offline_approval', 'change_password'} & TOOLS.keys())
        for tool in specs:
            self.assertLessEqual(len(tool.name), 32)
            json.loads(tool.model_dump_json())
        primary = self.confirm(self.run_tool('create_quotation_draft', {'job_id': self.job.pk}))
        quote = Quotation.objects.get(pk=primary['data']['quotation']['id'])
        args = {'quotation_id': quote.pk}
        part = self.run_tool('add_quotation_line', {**args, 'charge': {'kind': 'part', 'item_id': self.item.pk, 'quantity': 2}})
        self.item.billing_unit_price = '120.00'
        self.item.save(update_fields=['billing_unit_price'])
        grant = part['confirmation']
        stale = confirm_tool(self.owner, grant['id'], grant['operation'], approved=True)
        self.assertEqual(stale['code'], 'stale_confirmation')
        self.confirm(self.run_tool('add_quotation_line', {**args, 'charge': {'kind': 'part', 'item_id': self.item.pk, 'quantity': 2}}))
        self.confirm(self.run_tool('add_quotation_line', {**args, 'charge': {
            'kind': 'labour', 'description': 'Fictional labour', 'unit_price': '400.00',
        }}))
        self.confirm(self.run_tool('set_quotation_discount', {**args, 'discount': '50.00'}))
        self.confirm(self.run_tool('send_quotation', args))
        self.assertEqual(self.run_tool('count_quotations', {'status': 'sent'})['data']['count'], 1)
        self.assertEqual(self.run_tool('search_quotations', {'query': quote.reference})['data']['matches'][0]['id'], quote.pk)
        detail = self.run_tool('get_quotation_details', args)
        self.assertEqual(detail['data']['quotation']['total'], '590.00')
        serialized = json.dumps(provider_result(detail))
        self.assertNotIn('590.00', serialized)
        self.assertNotIn(self.workshop_customer.full_name, serialized)
        self.assertNotIn('Fictional labour', serialized)
        self.assertEqual(execute_tool(self.outsider, 'get_quotation_details', args)['code'], 'not_found')
        self.assertEqual(self.run_tool('convert_quotation_to_draft', args)['code'], 'invalid_input')
        quote.refresh_from_db()
        approved = self.decide(quote)
        invoice = self.confirm(self.run_tool('convert_quotation_to_draft', args))['data']['invoice']
        self.assertEqual(invoice['total'], '350.00')
        revised = self.confirm(self.run_tool('revise_quotation', args))['data']['quotation']
        self.assertEqual(revised['revision'], 2)
        self.assertEqual(self.job.quotations.get(pk=approved.pk).status, 'approved')

    def test_notifications_and_reports_are_local_and_metadata_only_for_gemini(self):
        quote = self.decide(self.send(self.draft()))
        result = self.run_tool('list_unread_notifications')
        notice_id = result['data']['matches'][0]['id']
        notice = Notification.objects.get(pk=notice_id)
        self.assertNotIn(notice.message, json.dumps(provider_result(result)))
        self.assertEqual(self.run_tool('count_unread_notifications')['data']['count'], 1)
        self.assertEqual(self.run_tool('get_notification_details', {'notification_id': notice_id})['code'], 'ok')
        preview = self.run_tool('mark_notifications_read', {'all': True})
        self.assertIsNone(Notification.objects.get(pk=notice_id).read_at)
        self.confirm(preview)
        self.assertIsNotNone(Notification.objects.get(pk=notice_id).read_at)
        self.assertEqual(self.run_tool('get_business_preferences')['data']['summary']['timezone'], 'Asia/Dhaka')
        self.assertEqual(self.run_tool('compare_monthly_collections')['data']['summary']['this_month_collected'], '0.00')
        report = self.run_tool('get_operational_report', {'category': 'quotations'})
        self.assertTrue(report['data']['report_tables'])
        self.assertNotIn('Approved quotation value', json.dumps(provider_result(report)))

    def test_contextual_quotation_follow_up_and_explicit_confirm(self):
        session = {}
        with self.settings(GEMINI_ALLOWED_WORKSHOP_IDS=str(self.workshop.pk), GEMINI_API_KEY='fictional-mock-key'), \
                patch('assistant.gemini_client.genai.Client') as sdk:
            generate = sdk.return_value.__enter__.return_value.models.generate_content
            generate.return_value = model_reply(tool_call('create_quotation_draft', {'job_id': self.job.pk}))
            proposal = run_turn(self.owner, session, f'Create a quotation for {self.job.reference}')
            self.assertEqual(proposal['code'], 'confirmation_required')
            self.assertEqual(run_turn(self.owner, session, 'yes')['code'], 'confirmation_required')
            self.assertFalse(self.job.quotations.exists())
            saved = resolve_pending(self.owner, session, approved=True)
            self.assertEqual(saved['code'], 'ok')
            response = run_turn(self.owner, session, 'Show that quotation')
            self.assertEqual(response['code'], 'ok')
            self.assertEqual(response['tool_results'][0]['data']['quotation']['reference'], self.job.quotations.get().reference)
            self.assertEqual(run_turn(self.owner, session, 'How many quotations are waiting for approval?')['code'], 'ok')
            generate.assert_called_once()
