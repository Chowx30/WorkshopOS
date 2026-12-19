const EARTH_RADIUS_KM = 6371.0088;

export function parsePoint(latitude, longitude) {
    if ([latitude, longitude].some(value => (typeof value !== 'number' && typeof value !== 'string') || String(value).trim() === '')) {
        return null;
    }
    const lat = Number(latitude);
    const lng = Number(longitude);
    return Number.isFinite(lat) && Number.isFinite(lng) && Math.abs(lat) <= 90 && Math.abs(lng) <= 180
        ? [lat, lng] : null;
}

export function haversineKm(first, second) {
    const radians = degrees => degrees * Math.PI / 180;
    const [lat1, lng1] = first.map(radians);
    const [lat2, lng2] = second.map(radians);
    const squareSine = angle => Math.sin(angle / 2) ** 2;
    const a = squareSine(lat2 - lat1) + Math.cos(lat1) * Math.cos(lat2) * squareSine(lng2 - lng1);
    return 2 * EARTH_RADIUS_KM * Math.asin(Math.sqrt(Math.max(0, Math.min(1, a))));
}

export function nearbyRecords(records, point, radius, order) {
    const scored = records.map(record => ({ ...record, distance: point ? haversineKm(point, record.coordinates) : null }));
    if (!point) return scored;
    const matches = radius ? scored.filter(record => record.distance <= radius + 1e-9) : scored;
    if (order === 'nearest') matches.sort((left, right) => left.distance - right.distance);
    return matches;
}

export function approximateDistance(distance) {
    return distance < 1 ? `Approx. ${Math.round(distance * 1000)} m` : `Approx. ${distance.toFixed(1)} km`;
}

export function requestLocation(navigator, secureContext) {
    if (!secureContext) return Promise.reject(new Error('Location is available on HTTPS or localhost.'));
    if (!navigator.geolocation) return Promise.reject(new Error('This browser does not support location access.'));
    const errors = {
        1: 'Location permission was denied. You can still browse all workshops.',
        2: 'Your location is unavailable. Try again or browse without it.',
        3: 'Location lookup timed out. Try again or browse without it.',
    };
    return new Promise((resolve, reject) => {
        navigator.geolocation.getCurrentPosition(position => {
            const point = parsePoint(position.coords.latitude, position.coords.longitude);
            if (point) resolve(point);
            else reject(new Error(errors[2]));
        }, error => reject(new Error(errors[error.code] || errors[2])), {
            enableHighAccuracy: false, maximumAge: 0, timeout: 10000,
        });
    });
}
