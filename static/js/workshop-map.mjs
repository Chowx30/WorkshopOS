export const DHAKA = [23.8103, 90.4125];

export function mountMap(panel, leaflet, tiles) {
    const status = panel.querySelector('[data-map-message]');
    if (!leaflet || !tiles?.url) {
        status.textContent = 'The map is unavailable. You can still use the information on this page.';
        return null;
    }
    const map = leaflet.map(panel.querySelector('[data-map-canvas]'), { scrollWheelZoom: false }).setView(DHAKA, 11);
    const layer = leaflet.tileLayer(tiles.url, {
        maxZoom: 19, updateWhenIdle: true, referrerPolicy: 'strict-origin-when-cross-origin',
    });
    let failed = false;
    layer.on('loading', () => {
        failed = false;
        status.textContent = 'Loading map tiles…';
    });
    layer.on('tileerror', () => {
        failed = true;
        status.textContent = 'Map tiles could not load. You can still use the information on this page.';
    });
    layer.on('load', () => {
        if (!failed) status.textContent = '';
    });
    layer.addTo(map);
    return map;
}

export function workshopPopup(document, record) {
    const content = document.createElement('div');
    const title = document.createElement('strong');
    title.textContent = record.name;
    const details = document.createElement('p');
    details.textContent = [record.area, record.city, record.hours_label].filter(Boolean).join(' · ');
    const link = document.createElement('a');
    link.href = record.url;
    link.textContent = 'View Workshop';
    content.append(title, details, link);
    return content;
}

export function workshopMarkers({ map, leaflet, document, onSelect }) {
    const layer = leaflet.layerGroup().addTo(map);
    const markers = new Map();
    let selected = null;

    function select(id) {
        selected?.getElement()?.classList.remove('map-pin-selected');
        selected = markers.get(id) || null;
        selected?.getElement()?.classList.add('map-pin-selected');
    }

    return {
        replace(records) {
            layer.clearLayers();
            markers.clear();
            selected = null;
            for (const record of records) {
                const marker = leaflet.marker(record.coordinates, { title: record.name, alt: record.name })
                    .bindPopup(() => workshopPopup(document, record)).addTo(layer);
                marker.on('click', () => onSelect(record.id));
                markers.set(record.id, marker);
            }
            if (records.length) map.fitBounds(records.map(record => record.coordinates), { padding: [28, 28], maxZoom: 14 });
        },
        select,
        focus(id) {
            const marker = markers.get(id);
            if (!marker) return;
            select(id);
            map.panTo(marker.getLatLng());
            marker.openPopup();
        },
    };
}
