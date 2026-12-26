/**
 * Shared GPS Capture Utility (Commercial ERP/CRM)
 * Captures browser geolocation coordinates, accuracy (meters), and client timestamp (ms)
 * for Employee Attendance, Meeting Attendance, and field workflows.
 * All validation/distance checks are enforced strictly server-side.
 */
window.WEAGpsCapture = (function () {
    function describeError(err) {
        if (!err) return 'تعذر تحديد الموقع الجغرافي. يرجى المحاولة مرة أخرى.';
        switch (err.code) {
            case 1:
                return 'تم رفض إذن الوصول للموقع الجغرافي. يرجى السماح للمتصفح بالوصول إلى الموقع أو تقديم طلب استثناء.';
            case 2:
                return 'خدمة تحديد الموقع غير متاحة حالياً على هذا الجهاز. تأكد من تفعيل GPS.';
            case 3:
                return 'انتهت مهلة تحديد الموقع الجغرافي. يرجى المحاولة في مكان مفتوح أو إعادة المحاولة.';
            default:
                return 'حدث خطأ أثناء تحديد الموقع الجغرافي.';
        }
    }

    function capture(options) {
        const opts = Object.assign({
            enableHighAccuracy: true,
            timeout: 15000,
            maximumAge: 0,
        }, options || {});

        return new Promise(function (resolve, reject) {
            if (!navigator.geolocation) {
                reject({ code: 0, message: 'المتصفح لا يدعم خدمة تحديد الموقع GPS.' });
                return;
            }
            navigator.geolocation.getCurrentPosition(
                function (pos) {
                    resolve({
                        latitude: Number(pos.coords.latitude.toFixed(6)),
                        longitude: Number(pos.coords.longitude.toFixed(6)),
                        accuracy: pos.coords.accuracy != null ? Number(pos.coords.accuracy.toFixed(1)) : null,
                        timestamp_ms: pos.timestamp || Date.now(),
                    });
                },
                function (err) {
                    reject({
                        code: err ? err.code : 0,
                        message: describeError(err),
                    });
                },
                opts
            );
        });
    }

    return {
        capture: capture,
        describeError: describeError,
    };
})();
