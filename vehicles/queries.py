from django.db.models import F

from .models import PersonalVehicleAssociation, Vehicle


def workshop_vehicles(workshop):
    return Vehicle.objects.filter(workshop=workshop, customer__workshop=workshop)


def linked_workshop_vehicles(account):
    return Vehicle.objects.filter(customer__account=account, workshop_id=F('customer__workshop_id'))


def customer_vehicle_associations(account):
    return PersonalVehicleAssociation.objects.filter(
        personal_vehicle__owner=account, workshop_vehicle__in=linked_workshop_vehicles(account),
        workshop_id=F('workshop_vehicle__workshop_id'),
    )
