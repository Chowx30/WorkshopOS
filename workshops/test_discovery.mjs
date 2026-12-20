import assert from 'node:assert/strict';
import { test } from 'node:test';

import { approximateDistance, haversineKm, nearbyRecords, parsePoint, requestLocation } from '../static/js/workshop-location.mjs';
import { markerOptions, mountMap, workshopMarkers, workshopPopup } from '../static/js/workshop-map.mjs';

test('Leaflet marker images use manifest URLs for normal and high density screens', () => {
    const dataset = { markerUrl: '/static/marker.abc.png', retinaUrl: '/static/marker.def.png', shadowUrl: '/static/shadow.ghi.png' };
    const { icon } = markerOptions({ querySelector: () => ({ dataset }) }, { icon: options => options });
    assert.equal(icon.iconUrl, dataset.markerUrl);
    assert.equal(icon.iconRetinaUrl, dataset.retinaUrl);
    assert.equal(icon.shadowUrl, dataset.shadowUrl);
    assert.deepEqual(icon.iconAnchor, [12, 41]);
});

test('coordinates accept zero and inclusive geographic bounds', () => {
    assert.deepEqual(parsePoint('0', 0), [0, 0]);
    assert.deepEqual(parsePoint('-90', '180'), [-90, 180]);
    for (const point of [[null, 0], ['', 0], [' ', 0], [0, undefined], [91, 1], [1, -181], [NaN, 1], [true, 0]]) {
        assert.equal(parsePoint(...point), null);
    }
});

test('Haversine handles identical points, equator, dateline and antipodes', () => {
    assert.equal(haversineKm([0, 0], [0, 0]), 0);
    assert.ok(Math.abs(haversineKm([0, 0], [0, 1]) - 111.195) < 0.001);
    assert.ok(Math.abs(haversineKm([0, 179.5], [0, -179.5]) - 111.195) < 0.001);
    assert.ok(Number.isFinite(haversineKm([0, 0], [0, 180])));
});

test('distance and radius consider the entire result set before pagination', () => {
    const circle = [0, 0];
    const records = Array.from({ length: 14 }, (_, index) => ({ id: String(index), coordinates: [0, 0.1 + index / 100] }));
    const boundary = haversineKm(circle, records[0].coordinates);
    records.push({ id: 'nearest', coordinates: circle });
    const filtered = nearbyRecords(records, circle, boundary, 'nearest');
    assert.deepEqual(filtered.map(record => record.id), ['nearest', '0']);
    assert.ok(!nearbyRecords(records, circle, boundary - 0.01, 'nearest').some(record => record.id === '0'));
    assert.equal(nearbyRecords(records, circle, 0, 'nearest')[0].id, 'nearest');
    assert.deepEqual(nearbyRecords(records, circle, 0, 'name').map(record => record.id), records.map(record => record.id));
    assert.deepEqual(nearbyRecords(records, null, 2, 'nearest').map(record => record.id), records.map(record => record.id));
    assert.equal(approximateDistance(0.2226), 'Approx. 223 m');
    assert.equal(approximateDistance(12.345), 'Approx. 12.3 km');
});

test('location success requests one position without watch or persistent APIs', async () => {
    let calls = 0;
    const navigator = { geolocation: { getCurrentPosition(resolve, reject, options) {
        calls += 1;
        assert.equal(options.maximumAge, 0);
        assert.equal(options.timeout, 10000);
        resolve({ coords: { latitude: 0, longitude: 0 } });
    } } };
    assert.deepEqual(await requestLocation(navigator, true), [0, 0]);
    assert.equal(calls, 1);
});

test('location errors distinguish denial, timeout, unavailable, unsupported and insecure contexts', async () => {
    for (const [code, message] of [[1, /denied/], [2, /unavailable/], [3, /timed out/]]) {
        await assert.rejects(requestLocation({ geolocation: { getCurrentPosition(resolve, reject) { reject({ code }); } } }, true), message);
    }
    await assert.rejects(requestLocation({}, true), /does not support/);
    await assert.rejects(requestLocation({}, false), /HTTPS/);
});

function element(tag) {
    return { tag, children: [], textContent: '', append(...children) { this.children.push(...children); } };
}

test('popup builds text nodes and preserves hostile workshop text as text', () => {
    const name = '</script><img src=x onerror=alert(1)>';
    const popup = workshopPopup({ createElement: element }, { name, city: '<b>Dhaka</b>', hours_label: 'Open now', url: '/customer/workshops/1/' });
    assert.deepEqual(popup.children.map(child => child.tag), ['strong', 'p', 'a']);
    assert.equal(popup.children[0].textContent, name);
    assert.equal(popup.children[1].textContent, '<b>Dhaka</b> · Open now');
    assert.equal(popup.children[2].href, '/customer/workshops/1/');
});

test('missing library and failed map tiles leave a clear fallback message', () => {
    const status = element('p');
    const panel = { querySelector: () => status };
    assert.equal(mountMap(panel, null, {}), null);
    assert.match(status.textContent, /still use/);
    const events = {};
    const map = { setView() { return this; } };
    const leaflet = {
        map: () => map,
        tileLayer(url, options) {
            assert.equal(url, 'https://example.invalid/{z}/{x}/{y}.png');
            assert.equal(options.referrerPolicy, 'strict-origin-when-cross-origin');
            return { on(name, handler) { events[name] = handler; }, addTo() {} };
        },
    };
    assert.equal(mountMap(panel, leaflet, { url: 'https://example.invalid/{z}/{x}/{y}.png' }), map);
    events.loading();
    assert.match(status.textContent, /Loading/);
    events.tileerror();
    events.load();
    assert.match(status.textContent, /tiles could not load/);
    events.loading();
    events.load();
    assert.equal(status.textContent, '');
});

test('directory marker clicks select matching cards and filters remove old markers', () => {
    const selected = [];
    const pins = [];
    const map = { fitBounds() {}, panTo(point) { this.center = point; } };
    const layer = { addTo() { return this; }, clearLayers() { pins.length = 0; } };
    const leaflet = {
        layerGroup: () => layer,
        marker(point) {
            const classes = new Set();
            return {
                classes, on(name, event) { this.click = event; },
                bindPopup() { return this; }, addTo() { pins.push(this); return this; },
                getElement() { return { classList: { add: name => classes.add(name), remove: name => classes.delete(name) } }; },
                getLatLng: () => point, openPopup() { this.opened = true; },
            };
        },
    };
    const controller = workshopMarkers({ map, leaflet, document: { querySelector: () => null }, onSelect: id => selected.push(id) });
    const first = { id: '1', name: 'First', coordinates: [1, 2] };
    const second = { id: '2', name: 'Second', coordinates: [3, 4] };
    controller.replace([first, second]);
    pins[0].click();
    assert.deepEqual(selected, ['1']);
    controller.focus('2');
    assert.deepEqual(map.center, second.coordinates);
    assert.equal(pins[1].opened, true);
    assert.ok(pins[1].classes.has('map-pin-selected'));
    controller.replace([first]);
    controller.focus('2');
    assert.equal(pins.length, 1);
    assert.equal(pins[0].opened, undefined);
});
