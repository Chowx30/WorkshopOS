import { approximateDistance, nearbyRecords, parsePoint, requestLocation } from './workshop-location.mjs';
import { markerOptions, mountMap, workshopMarkers } from './workshop-map.mjs';

const PAGE_SIZE = 12;

function readJson(root, id) {
    const source = root.querySelector(`#${id}`);
    return source ? JSON.parse(source.textContent) : null;
}

function initProfileMap(panel, tiles) {
    const map = mountMap(panel, window.L, tiles);
    const point = readJson(document, 'workshop-map-point');
    if (map && point) {
        const options = markerOptions(document, window.L);
        window.L.marker(point, { ...options, title: 'Workshop location', alt: 'Workshop location' }).addTo(map);
        map.setView(point, 15);
    }
}

function initLocationEditor(panel, tiles) {
    const form = panel.closest('[data-workshop-location-form]');
    const latitude = form.elements.latitude;
    const longitude = form.elements.longitude;
    const map = mountMap(panel, window.L, tiles);
    const options = markerOptions(document, window.L);
    let marker;

    function showPoint(point, center = false) {
        if (!map) return;
        if (!point) {
            marker?.remove();
            marker = null;
            return;
        }
        if (!marker) {
            marker = window.L.marker(point, { ...options, draggable: true, title: 'Workshop location', alt: 'Workshop location' }).addTo(map);
            marker.on('dragend', () => setInputs(map.wrapLatLng(marker.getLatLng())));
        }
        marker.setLatLng(point);
        if (center) map.setView(point, 15);
    }

    function setInputs({ lat, lng }, center = false) {
        latitude.value = lat.toFixed(6);
        longitude.value = lng.toFixed(6);
        showPoint([Number(latitude.value), Number(longitude.value)], center);
    }

    showPoint(parsePoint(latitude.value, longitude.value), true);
    map?.on('click', event => setInputs(map.wrapLatLng(event.latlng)));
    for (const input of [latitude, longitude]) {
        input.addEventListener('change', () => showPoint(parsePoint(latitude.value, longitude.value), true));
    }

    const button = form.querySelector('[data-owner-location]');
    const message = form.querySelector('[data-owner-location-message]');
    form.querySelector('[data-owner-location-controls]').hidden = false;
    button.addEventListener('click', async () => {
        button.disabled = true;
        message.textContent = 'Looking for your location…';
        try {
            const [lat, lng] = await requestLocation(navigator, window.isSecureContext);
            setInputs({ lat, lng }, true);
            message.textContent = 'Location selected. Save changes to keep it.';
        } catch (error) {
            message.textContent = error.message;
        } finally {
            button.disabled = false;
        }
    });
}

function initDiscovery(root, tiles) {
    const find = selector => root.querySelector(selector);
    const form = find('[data-discovery-filters]');
    const results = find('[data-results-root]');
    const filterMessage = find('[data-filter-message]');
    const locationMessage = find('[data-location-message]');
    const useLocation = find('[data-use-location]');
    const clearLocation = find('[data-clear-location]');
    const radius = find('[data-radius]');
    const sort = find('[data-sort]');
    const layout = find('[data-discovery-layout]');
    const narrow = window.matchMedia('(max-width: 991.98px)');
    let records;
    let cards;
    let point = null;
    let locationRequest = 0;
    let activePage = 1;
    let selected = null;
    let visibleRecords = [];
    let request;
    let map;
    let markers;
    let attemptedMap = false;
    let markersDirty = true;

    function select(id, fromMap = false) {
        selected = id;
        for (const [key, card] of cards) {
            card.classList.toggle('is-selected', key === id);
            card.querySelector('[data-show-on-map]').setAttribute('aria-pressed', String(key === id));
        }
        markers?.select(id);
        if (fromMap && !narrow.matches) cards.get(id)?.scrollIntoView({ block: 'nearest' });
    }

    function showMap() {
        if (narrow.matches && layout.dataset.view !== 'map') return;
        if (!attemptedMap) {
            attemptedMap = true;
            map = mountMap(find('[data-map-mode="directory"]'), window.L, tiles);
            if (map) markers = workshopMarkers({ map, leaflet: window.L, document, onSelect: id => select(id, true) });
        }
        map?.invalidateSize({ pan: false });
        if (markers && markersDirty) {
            markers.replace(visibleRecords);
            markers.select(selected);
            markersDirty = false;
        }
    }

    function changeView(view) {
        layout.dataset.view = view;
        for (const button of root.querySelectorAll('[data-switch-view]')) {
            button.setAttribute('aria-pressed', String(button.dataset.switchView === view));
        }
        if (view === 'map') showMap();
    }

    function render() {
        const all = nearbyRecords(records, point, Number(radius.value), sort.value);
        const pageCount = Math.max(1, Math.ceil(all.length / PAGE_SIZE));
        activePage = Math.min(activePage, pageCount);
        visibleRecords = all.slice((activePage - 1) * PAGE_SIZE, activePage * PAGE_SIZE);
        markersDirty = true;
        const visibleIds = new Set(visibleRecords.map(record => record.id));
        for (const [id, card] of cards) card.hidden = !visibleIds.has(id);
        for (const record of visibleRecords) {
            const card = cards.get(record.id);
            const distance = card.querySelector('[data-distance]');
            distance.textContent = point ? approximateDistance(record.distance) : '';
            distance.hidden = !point;
            find('[data-workshop-cards]').append(card);
        }
        select(null);
        const empty = find('[data-no-results]');
        empty.hidden = Boolean(all.length);
        if (records.length && !all.length) find('[data-no-results-text]').textContent = 'No workshops within this distance.';
        find('[data-result-count]').textContent = `${all.length} workshop${all.length === 1 ? '' : 's'} found`;
        find('[data-directory-pages]').hidden = pageCount === 1;
        find('[data-page-label]').textContent = `Page ${activePage} of ${pageCount}`;
        find('[data-page-previous]').disabled = activePage === 1;
        find('[data-page-next]').disabled = activePage === pageCount;
        showMap();
    }

    function readResults() {
        records = readJson(results, 'discovery-markers') || [];
        cards = new Map([...results.querySelectorAll('[data-workshop-id]')].map(card => [card.dataset.workshopId, card]));
        if (window.L && tiles?.url) {
            for (const card of cards.values()) card.querySelector('[data-show-on-map]').hidden = false;
        }
        activePage = 1;
        render();
    }

    async function fetchResults() {
        request?.abort();
        const pending = new AbortController();
        request = pending;
        const url = new URL(form.action);
        // Only form search terms are sent. Coordinates, distance and radius stay in memory.
        url.search = new URLSearchParams(new FormData(form)).toString();
        filterMessage.hidden = false;
        filterMessage.textContent = 'Loading workshops…';
        results.setAttribute('aria-busy', 'true');
        try {
            const response = await fetch(url, { headers: { 'X-Workshop-Results': '1' }, signal: pending.signal });
            if (!response.ok) throw new Error('Workshop search failed');
            if (response.redirected) {
                window.location.assign(response.url);
                return;
            }
            const html = new DOMParser().parseFromString(await response.text(), 'text/html');
            const fragment = html.querySelector('[data-results-fragment]');
            if (!fragment) throw new Error('Workshop results missing');
            if (pending.signal.aborted) return;
            results.replaceChildren(fragment);
            history.replaceState(null, '', url);
            readResults();
            filterMessage.hidden = true;
        } catch (error) {
            if (pending.signal.aborted) return;
            filterMessage.textContent = 'Could not refresh workshops. The previous results are still available. Try again.';
        } finally {
            if (!pending.signal.aborted) results.removeAttribute('aria-busy');
        }
    }

    function setLocation(value) {
        point = value;
        radius.disabled = !point;
        sort.querySelector('[value="nearest"]').disabled = !point;
        clearLocation.hidden = !point;
        if (!point) radius.value = '';
        sort.value = point ? 'nearest' : 'name';
        activePage = 1;
        render();
    }

    useLocation.addEventListener('click', async () => {
        const attempt = ++locationRequest;
        useLocation.disabled = true;
        locationMessage.textContent = 'Looking for your location…';
        try {
            const current = await requestLocation(navigator, window.isSecureContext);
            if (attempt !== locationRequest) return;
            setLocation(current);
            locationMessage.textContent = 'Location available. Nearby workshops are shown first.';
        } catch (error) {
            if (attempt === locationRequest) locationMessage.textContent = error.message;
        } finally {
            if (attempt === locationRequest) useLocation.disabled = false;
        }
    });
    clearLocation.addEventListener('click', () => {
        locationRequest += 1;
        useLocation.disabled = false;
        setLocation(null);
        locationMessage.textContent = 'Location cleared.';
        useLocation.focus();
    });
    for (const control of [radius, sort]) control.addEventListener('change', () => { activePage = 1; render(); });
    find('[data-page-previous]').addEventListener('click', () => { activePage -= 1; render(); });
    find('[data-page-next]').addEventListener('click', () => { activePage += 1; render(); });
    form.addEventListener('submit', event => {
        event.preventDefault();
        fetchResults();
    });
    find('[data-clear-filters]').addEventListener('click', event => {
        event.preventDefault();
        form.elements.q.value = '';
        form.elements.category.value = '';
        form.elements.open_now.checked = false;
        radius.value = '';
        sort.value = 'name';
        fetchResults();
    });
    root.addEventListener('click', event => {
        const toggle = event.target.closest('[data-switch-view]');
        if (toggle) changeView(toggle.dataset.switchView);
        const mapButton = event.target.closest('[data-show-on-map]');
        const card = event.target.closest('[data-workshop-id]');
        if (!card || (!mapButton && event.target.closest('a, button')) || !window.L || !tiles?.url) return;
        const id = card.dataset.workshopId;
        changeView('map');
        select(id);
        markers?.focus(id);
        if (narrow.matches) find('[data-map-canvas]').focus();
    });
    narrow.addEventListener('change', showMap);
    find('[data-location-controls]').hidden = false;
    find('[data-view-controls]').hidden = false;
    layout.dataset.view = 'list';
    readResults();
}

// Wait for the local deferred Leaflet script, including when the browser serves this module from cache.
document.addEventListener('DOMContentLoaded', () => {
    const tiles = readJson(document, 'workshop-map-tiles');
    const discovery = document.querySelector('[data-discovery]');
    if (discovery) initDiscovery(discovery, tiles);
    const panel = document.querySelector('[data-map-mode="editor"], [data-map-mode="static"]');
    if (panel?.dataset.mapMode === 'editor') initLocationEditor(panel, tiles);
    if (panel?.dataset.mapMode === 'static') initProfileMap(panel, tiles);
});
