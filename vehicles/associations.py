from django.core.exceptions import ValidationError
from django.db import IntegrityError

from accounts.models import User
from config.db_errors import is_unique_conflict

from .models import PersonalVehicleAssociation
from .queries import linked_workshop_vehicles


def available_workshop_vehicles(account, personal_vehicle):
    return linked_workshop_vehicles(account).filter(personal_association__isnull=True).exclude(
        workshop_id__in=personal_vehicle.workshop_associations.values('workshop_id'),
    )


def associate_workshop_vehicle(account, personal_vehicle, workshop_vehicle_id):
    error_message = 'Choose an available vehicle from a workshop linked to this account.'
    if (account.role != User.Role.CUSTOMER or not account.is_active or personal_vehicle.owner_id != account.pk):
        raise ValidationError(error_message)
    workshop_id = available_workshop_vehicles(account, personal_vehicle).filter(
        pk=workshop_vehicle_id,
    ).values_list('workshop_id', flat=True).first()
    if workshop_id is None:
        raise ValidationError(error_message)
    try:
        return PersonalVehicleAssociation.objects.create(
            personal_vehicle=personal_vehicle, workshop_vehicle_id=workshop_vehicle_id, workshop_id=workshop_id,
        )
    except IntegrityError as error:
        if not (is_unique_conflict(
            error, constraint='personal_vehicle_one_record_per_workshop',
            sqlite_target='vehicles_personalvehicleassociation.personal_vehicle_id, vehicles_personalvehicleassociation.workshop_id',
        ) or is_unique_conflict(
            error, constraint='vehicles_personalvehicleassociation_workshop_vehicle_id_key',
            sqlite_target='vehicles_personalvehicleassociation.workshop_vehicle_id',
        )):
            raise
        raise ValidationError(error_message) from error
