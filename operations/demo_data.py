from datetime import time, timedelta
from decimal import Decimal
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from accounts.models import User
from billing.services import create_invoice, invoice_preview, issue_invoice, record_payment
from bookings.conversion import convert_booking
from bookings.services import appointment_in_dhaka, cancel_booking, create_booking, decide_booking
from inventory.models import InventoryItem
from job_cards.models import JobCard
from job_cards.operations import add_customer_progress, set_job_part_quantity
from quotations.services import convert_quote, create_quote, decide_quote, preview_quote, save_draft, send_quote
from vehicles.models import PersonalVehicle
from workshops.models import Technician, Workshop, WorkshopService
from workshops.operating_hours import WEEKDAYS, WORKSHOP_TIME_ZONE, save_weekly_operating_hours
from workspace.models import AccountPreferences, DocumentDefaults

from .models import DemoDataset


DATASET = 'faculty-dhaka-v1'
ACCOUNTS = {
    'tejgaon_owner': ('faculty12_tejgaon_owner', User.Role.WORKSHOP_ADMIN, 'Anika', 'Demo'),
    'uttara_owner': ('faculty12_uttara_owner', User.Role.WORKSHOP_ADMIN, 'Nabil', 'Demo'),
    'customer_one': ('faculty12_car_owner', User.Role.CUSTOMER, 'Tahmid', 'Demo'),
    'customer_two': ('faculty12_second_car', User.Role.CUSTOMER, 'Nusrat', 'Demo'),
}
WORKSHOPS = {
    'tejgaon_owner': ('Tejgaon Motor Lab (Faculty Demo)', 'Tejgaon', '23.755410', '90.400320'),
    'uttara_owner': ('Uttara Hybrid Studio (Faculty Demo)', 'Uttara', '23.874620', '90.398240'),
}
SERVICE_DATA = (
    ('Brake system inspection', 'brakes', 'fixed', '1250.00', 30),
    ('Computer diagnosis', 'diagnostics', 'starting_from', '1800.00', 45),
    ('Hybrid battery evaluation', 'hybrid_ev', 'inspection', None, 75),
)


def save(model, /, **fields):
    row = model(**fields)
    row.full_clean()
    row.save()
    return row


def dataset_status(state):
    if state:
        owners = {username: role for username, role, _, _ in ACCOUNTS.values()}
        identities = dict(User.objects.filter(pk__in=state.account_ids).values_list('username', 'role'))
        actual_workshops = dict(Workshop.objects.filter(pk__in=state.workshop_ids).values_list('owner__username', 'name'))
        intended_workshops = {ACCOUNTS[key][0]: value[0] for key, value in WORKSHOPS.items()}
        if identities != owners or actual_workshops != intended_workshops:
            raise ValidationError('The existing demo marker has missing or changed identities. Review the records before rerunning.')
        return 'existing'
    if (User.objects.filter(username__in=[data[0] for data in ACCOUNTS.values()]).exists()
            or Workshop.objects.filter(name__in=[data[0] for data in WORKSHOPS.values()]).exists()):
        raise ValidationError('A demo account name or workshop name already exists without a matching dataset marker.')
    return 'new'


def get_token(quote):
    return preview_quote(quote)['revision_token']


def draft_quote(owner, job, part, *, labour='850.00', previous=None):
    quote, _ = create_quote(owner, job.pk, previous_id=previous.pk if previous else None, token=get_token(previous) if previous else None)
    return save_draft(owner, job.pk, quote.pk, token=get_token(quote), validity_days=14, discount=Decimal('50.00'),
                      terms='Review and approve the itemized estimate before work begins.', remarks='Fictional faculty demonstration.',
                      charges=[
                          {'kind': 'labour', 'description': 'Brake inspection and fitting', 'quantity': 1, 'unit_price': Decimal(labour)},
                          {'kind': 'part', 'item_id': part.pk, 'quantity': 2, 'unit_price': part.billing_unit_price},
                      ])


def decide(owner, customer, job, quote, decision):
    quote = send_quote(owner, job.pk, quote.pk, token=get_token(quote))
    return decide_quote(customer, job.pk, quote.pk, token=get_token(quote), decision=decision, source='portal',
                        reason='Please review the labour estimate.' if decision == 'rejected' else '')


def status(job, owner, value):
    job.status = value
    job.save(update_fields=['status', 'updated_at'], actor=owner)


def invoice_work(owner, customer, job, part, *, full_payment):
    approved = decide(owner, customer, job, draft_quote(owner, job, part), 'approved')
    status(job, owner, JobCard.Status.IN_PROGRESS)
    set_job_part_quantity(owner, job.pk, item_id=part.pk, quantity=1, revision=0, token=uuid4())
    add_customer_progress(owner, job.pk, message='A technician fitted and tested the replacement part.', token=uuid4())
    status(job, owner, JobCard.Status.COMPLETED)
    invoice, _ = convert_quote(owner, job.pk, approved.pk, token=get_token(approved), invoice_token='')
    invoice, _ = issue_invoice(owner, job.pk, revision=invoice_preview(invoice)['revision'])
    record_payment(owner, job.pk, amount=Decimal('400.25'), method='cash', transaction_reference='', token=uuid4())
    if full_payment:
        record_payment(owner, job.pk, amount=invoice.grand_total - Decimal('400.25'), method='bkash',
                       transaction_reference='', token=uuid4())


def populate_workshop(owner, customer, shop, vehicle, variant):
    service = None
    for label, category, pricing, price, duration in SERVICE_DATA:
        row = save(WorkshopService, workshop=shop, name=label, category=category, pricing_type=pricing,
                   base_price=Decimal(price) if price else None, duration_minutes=duration)
        if service is None:
            service = row
    save_weekly_operating_hours(shop, {
        day: {'is_closed': day == 3, 'opens_at': None if day == 3 else time(9), 'closes_at': None if day == 3 else time(17 if day == 4 else 18)}
        for day in WEEKDAYS
    })
    save(DocumentDefaults, workshop=shop, quotation_validity_days=14, quotation_terms='Confirm work before parts are issued.',
         invoice_footer='Fictional WorkshopOS faculty demonstration.', payment_instructions='Record workshop receipts against the issued invoice.')
    technician = save(Technician, workshop=shop, full_name=f'Samir Demo {variant}', phone='0000000000',
                      specialization='general', experience_years=7)
    part = save(InventoryItem, workshop=shop, part_name='Brake pad kit', part_number=f'DEMO-PAD-{variant}',
                category='Brakes', quantity=12, reorder_level=3, unit_price=Decimal('115.50'), billing_unit_price=Decimal('175.25'))
    save(InventoryItem, workshop=shop, part_name='Cabin air filter', part_number=f'DEMO-CAB-{variant}',
         category='Filters', quantity=2, reorder_level=3, unit_price=Decimal('550.00'), billing_unit_price=Decimal('750.00'))
    save(InventoryItem, workshop=shop, part_name='Auxiliary coolant hose', part_number=f'DEMO-HOSE-{variant}',
         category='Cooling', quantity=0, reorder_level=2, unit_price=Decimal('620.00'), billing_unit_price=Decimal('890.00'))

    def book(offset):
        day = timezone.localdate(timezone=WORKSHOP_TIME_ZONE) + timedelta(days=offset)
        while day.weekday() == 3:
            day += timedelta(days=1)
        return create_booking(customer, workshop_id=shop.pk, service_id=service.pk, vehicle_id=vehicle.pk,
                              appointment_at=appointment_in_dhaka(day, time(10)), submission_token=uuid4(),
                              contact_name=customer.get_full_name(), contact_phone='0000000000', contact_email=customer.email,
                              complaint='Fictional brake vibration and routine safety check.')

    converted = book(2)
    decide_booking(owner, converted.pk, 'accepted')
    active, _ = convert_booking(owner, converted.pk, customer_choice='new', vehicle_choice='new')
    decide_booking(owner, book(6).pk, 'accepted')
    decide_booking(owner, book(9).pk, 'rejected', reason='Fictional service schedule has changed.')
    cancel_booking(customer, book(12).pk, as_customer=True, reason='Fictional appointment rescheduled.')
    book(15)
    active.technician = technician
    active.diagnosis = 'Fictional front axle inspection completed.'
    active.save(update_fields=['technician', 'diagnosis', 'updated_at'], actor=owner)
    status(active, owner, JobCard.Status.DIAGNOSING)
    prior = decide(owner, customer, active, draft_quote(owner, active, part, labour='950.00'), 'rejected')
    decide(owner, customer, active, draft_quote(owner, active, part, previous=prior), 'approved')
    status(active, owner, JobCard.Status.IN_PROGRESS)
    set_job_part_quantity(owner, active.pk, item_id=part.pk, quantity=2, revision=0, token=uuid4())
    add_customer_progress(owner, active.pk, message='Brake fitting has started. The vehicle will be tested before handover.', token=uuid4())

    def other_job(complaint):
        return save(JobCard, workshop=shop, customer=active.customer, vehicle=active.vehicle,
                    technician=technician, complaint=complaint)

    pending = other_job('Fictional routine inspection and handover')
    draft_quote(owner, pending, part)
    diagnosing = other_job('Fictional brake vibration under load')
    status(diagnosing, owner, JobCard.Status.DIAGNOSING)
    sent = draft_quote(owner, diagnosing, part)
    send_quote(owner, diagnosing.pk, sent.pk, token=get_token(sent))
    create_invoice(owner, diagnosing.pk)
    invoice_work(owner, customer, other_job('Fictional front brake noise when stopping'), part, full_payment=True)
    invoice_work(owner, customer, other_job('Fictional post-monsoon inspection'), part, full_payment=False)


@sensitive_variables('credentials')
@transaction.atomic
def seed_dataset(credentials):
    state, created = DemoDataset.objects.get_or_create(pk=DATASET)
    if not created:
        return dataset_status(state), state
    dataset_status(None)
    accounts = {}
    for key, (username, role, first, last) in ACCOUNTS.items():
        account = User(username=username, role=role, first_name=first, last_name=last, email=f'{username}@example.com')
        account.set_password(credentials[key])
        account.full_clean()
        account.save()
        accounts[key] = account
        save(AccountPreferences, account=account, spoken_replies=False)
    for index, (key, (name, area, lat, lon)) in enumerate(WORKSHOPS.items(), 1):
        owner = accounts[key]
        customer = accounts['customer_one' if index == 1 else 'customer_two']
        shop = save(Workshop, owner=owner, name=name, city='Dhaka', area=area, address=f'Fictional Workshop Lane {index}',
                    email=f'faculty-workshop-{index}@example.com', latitude=Decimal(lat), longitude=Decimal(lon),
                    description='Fictional Bangladesh workshop for a university demonstration.', is_discoverable=True)
        garage = save(PersonalVehicle, owner=customer, registration_number=f'DHA-DEMO-12-{index}',
                      make='Toyota', model='Axio' if index == 1 else 'Aqua', year=2018 + index, color='Silver')
        populate_workshop(owner, customer, shop, garage, index)
        state.workshop_ids.append(shop.pk)
    state.account_ids = [account.pk for account in accounts.values()]
    state.save(update_fields=['workshop_ids', 'account_ids'])
    return 'created', state
