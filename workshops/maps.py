from urllib.parse import urlencode, urlsplit

from django.conf import settings


def coordinates(workshop):
    if workshop.latitude is None or workshop.longitude is None:
        return None
    return [float(workshop.latitude), float(workshop.longitude)]


def directions_url(workshop):
    return 'https://www.google.com/maps/dir/?' + urlencode({
        'api': 1, 'destination': f'{workshop.latitude},{workshop.longitude}', 'travelmode': 'driving',
    })


class WorkshopMapMixin:
    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        # OSM needs a browser referrer. Cross-origin requests receive just the origin.
        response['Referrer-Policy'] = 'strict-origin-when-cross-origin'
        return response

    def get_context_data(self, **kwargs):
        link = settings.WORKSHOP_MAP_ATTRIBUTION_URL
        return super().get_context_data(
            map_tiles={'url': settings.WORKSHOP_MAP_TILE_URL},
            map_attribution=settings.WORKSHOP_MAP_ATTRIBUTION,
            map_copyright_url=link if urlsplit(link).scheme == 'https' else '',
            **kwargs,
        )
