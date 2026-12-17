from .models import Vehicle


def workshop_vehicles(workshop):
    return Vehicle.objects.filter(workshop=workshop, customer__workshop=workshop)
