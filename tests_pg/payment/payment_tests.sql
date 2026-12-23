-- =====================================================================
-- MAX Booking. Задача 2.3.1.1 — матрица оплаты услуг (редакция 2, CHANGE-017).
-- payment_tests.sql — 65 тестов ограничений из payment_sandbox.sql.
-- PostgreSQL 17. Запуск: psql -X -v ON_ERROR_STOP=1 -f payment_sandbox.sql -f payment_tests.sql
-- Только временные таблицы (tmp_payments, tmp_payment_test_log); все удаления —
-- с явным квалификатором pg_temp; постоянные объекты не затрагиваются
-- (тесты S1–S2 проверяют это фактически).
-- Негативные тесты сверяют ожидаемый SQLSTATE: 23514 (CHECK), 23502 (NOT NULL);
-- произвольная ошибка не засчитывается как успех.
-- Повторный запуск в одной сессии безопасен (TEMP, пересоздание).
-- Репозиторий SHA: 3e0621e8a95f3bc71f9e58e42a1b310418cb1b80, 23.12.2026
-- =====================================================================

DROP TABLE IF EXISTS pg_temp.tmp_payment_test_log;

CREATE TEMP TABLE tmp_payment_test_log (
    test_id       text,
    scenario      text,
    expected      text,   -- 'accept' | 'reject' | 'preserve'
    expected_code text,   -- NULL для accept/preserve; '23514' | '23502' для reject
    actual        text,
    ok            boolean
);

-- Успех: итог 1000, оплата NULL -> unknown
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, NULL, 'unknown', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('P1', 'итог 1000, оплата NULL -> unknown', 'accept', NULL, 'accept: строка принята', TRUE);
    EXCEPTION WHEN OTHERS THEN
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('P1', 'итог 1000, оплата NULL -> unknown', 'accept', NULL, 'reject: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Успех: итог 1000, оплата 0 -> unpaid
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 0, 'unpaid', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('P2', 'итог 1000, оплата 0 -> unpaid', 'accept', NULL, 'accept: строка принята', TRUE);
    EXCEPTION WHEN OTHERS THEN
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('P2', 'итог 1000, оплата 0 -> unpaid', 'accept', NULL, 'reject: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Успех: итог 1000, оплата 500 -> partially_paid
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 500, 'partially_paid', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('P3', 'итог 1000, оплата 500 -> partially_paid', 'accept', NULL, 'accept: строка принята', TRUE);
    EXCEPTION WHEN OTHERS THEN
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('P3', 'итог 1000, оплата 500 -> partially_paid', 'accept', NULL, 'reject: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Успех: итог 1000, оплата 1000 -> paid (paid_at заполнен)
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 1000, 'paid', '2026-12-23 11:00:00+03', 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('P4', 'итог 1000, оплата 1000 -> paid', 'accept', NULL, 'accept: строка принята', TRUE);
    EXCEPTION WHEN OTHERS THEN
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('P4', 'итог 1000, оплата 1000 -> paid', 'accept', NULL, 'reject: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Успех: итог 0, оплата 0 -> not_required
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (0, 0, 0, 0, 'not_required', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('P5', 'итог 0, оплата 0 -> not_required', 'accept', NULL, 'accept: строка принята', TRUE);
    EXCEPTION WHEN OTHERS THEN
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('P5', 'итог 0, оплата 0 -> not_required', 'accept', NULL, 'reject: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Успех: скидка 100%, итог 0 -> not_required
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 1000, 0, 0, 'not_required', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('P6', 'скидка 100%: итог 0 -> not_required', 'accept', NULL, 'accept: строка принята', TRUE);
    EXCEPTION WHEN OTHERS THEN
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('P6', 'скидка 100%: итог 0 -> not_required', 'accept', NULL, 'reject: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Успех: итог 800 (скидка 200), оплата 800 -> paid
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 200, 800, 800, 'paid', '2026-12-23 11:00:00+03', 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('P7', 'итог 800, оплата 800 -> paid', 'accept', NULL, 'accept: строка принята', TRUE);
    EXCEPTION WHEN OTHERS THEN
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('P7', 'итог 800, оплата 800 -> paid', 'accept', NULL, 'reject: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Отрицание: subtotal отрицательный
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (-1, 0, -1, NULL, 'unknown', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N1', 'subtotal -1', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N1', 'subtotal -1', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N1', 'subtotal -1', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Отрицание: скидка отрицательная
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, -1, 1001, NULL, 'unknown', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N2', 'скидка -1', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N2', 'скидка -1', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N2', 'скидка -1', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Отрицание: скидка больше стоимости
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (100, 200, -100, NULL, 'unknown', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N3', 'скидка 200 из 100', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N3', 'скидка 200 из 100', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N3', 'скидка 200 из 100', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Отрицание: отрицательный итог
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (500, 100, -400, NULL, 'unknown', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N4', 'итог -400', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N4', 'итог -400', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N4', 'итог -400', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Отрицание: итог не равен сумме без скидки
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 200, 799, NULL, 'unknown', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N5', 'итог 799 при 1000-200', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N5', 'итог 799 при 1000-200', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N5', 'итог 799 при 1000-200', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Отрицание: отрицательная оплата
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, -1, 'partially_paid', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N6', 'оплата -1 при partially_paid', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N6', 'оплата -1 при partially_paid', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N6', 'оплата -1 при partially_paid', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Отрицание: переплата
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 1001, 'partially_paid', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N7', 'оплата 1001 > итог 1000', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N7', 'оплата 1001 > итог 1000', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N7', 'оплата 1001 > итог 1000', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Отрицание: paid без суммы (paid_at заполнен)
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, NULL, 'paid', '2026-12-23 11:00:00+03', 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N8', 'paid с NULL-оплатой', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N8', 'paid с NULL-оплатой', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N8', 'paid с NULL-оплатой', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Отрицание: partially_paid без суммы
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, NULL, 'partially_paid', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N9', 'partially_paid с NULL-оплатой', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N9', 'partially_paid с NULL-оплатой', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N9', 'partially_paid с NULL-оплатой', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Отрицание: unpaid с NULL-оплатой (случай из проверки v1)
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, NULL, 'unpaid', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N10', 'unpaid с NULL-оплатой', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N10', 'unpaid с NULL-оплатой', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N10', 'unpaid с NULL-оплатой', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Отрицание: unknown с суммой
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 500, 'unknown', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N11', 'unknown с суммой 500', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N11', 'unknown с суммой 500', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N11', 'unknown с суммой 500', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Отрицание: paid с нулевой оплатой
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 0, 'paid', '2026-12-23 11:00:00+03', 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N12', 'paid с оплатой 0 при итоге 1000', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N12', 'paid с оплатой 0 при итоге 1000', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N12', 'paid с оплатой 0 при итоге 1000', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Отрицание: partially_paid с полной оплатой
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 1000, 'partially_paid', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N13', 'partially_paid с полной оплатой 1000', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N13', 'partially_paid с полной оплатой 1000', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N13', 'partially_paid с полной оплатой 1000', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Отрицание: partially_paid с нулевой оплатой
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 0, 'partially_paid', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N14', 'partially_paid с оплатой 0', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N14', 'partially_paid с оплатой 0', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N14', 'partially_paid с оплатой 0', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Отрицание: not_required при положительном итоге
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 0, 'not_required', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N15', 'not_required при итоге 1000', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N15', 'not_required при итоге 1000', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N15', 'not_required при итоге 1000', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Отрицание: paid при нулевом итоге
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (0, 0, 0, 0, 'paid', '2026-12-23 11:00:00+03', 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N16', 'paid при нулевом итоге', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N16', 'paid при нулевом итоге', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N16', 'paid при нулевом итоге', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Отрицание: неизвестный статус
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, NULL, 'frozen', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N17', 'неизвестный статус frozen', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N17', 'неизвестный статус frozen', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N17', 'неизвестный статус frozen', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- NOT NULL: subtotal_amount_minor
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (NULL, 0, 1000, NULL, 'unknown', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N18a', 'NULL в subtotal_amount_minor', 'reject', '23502', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23502' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N18a', 'NULL в subtotal_amount_minor', 'reject', '23502', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N18a', 'NULL в subtotal_amount_minor', 'reject', '23502', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- NOT NULL: discount_total_minor
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, NULL, 1000, NULL, 'unknown', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N18b', 'NULL в discount_total_minor', 'reject', '23502', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23502' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N18b', 'NULL в discount_total_minor', 'reject', '23502', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N18b', 'NULL в discount_total_minor', 'reject', '23502', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- NOT NULL: total_amount_minor
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, NULL, NULL, 'unknown', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N18c', 'NULL в total_amount_minor', 'reject', '23502', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23502' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N18c', 'NULL в total_amount_minor', 'reject', '23502', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N18c', 'NULL в total_amount_minor', 'reject', '23502', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- NOT NULL: payment_status
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, NULL, NULL, NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N18d', 'NULL в payment_status', 'reject', '23502', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23502' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N18d', 'NULL в payment_status', 'reject', '23502', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N18d', 'NULL в payment_status', 'reject', '23502', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- NOT NULL: currency_code
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, NULL, 'unknown', NULL, NULL);
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N18e', 'NULL в currency_code', 'reject', '23502', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23502' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N18e', 'NULL в currency_code', 'reject', '23502', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('N18e', 'NULL в currency_code', 'reject', '23502', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Граница: итог 1 копейка, оплата 0 -> unpaid
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1, 0, 1, 0, 'unpaid', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G1', 'итог 1, оплата 0 -> unpaid', 'accept', NULL, 'accept: строка принята', TRUE);
    EXCEPTION WHEN OTHERS THEN
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G1', 'итог 1, оплата 0 -> unpaid', 'accept', NULL, 'reject: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Граница: итог 1, оплата NULL -> unknown
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1, 0, 1, NULL, 'unknown', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G2', 'итог 1, оплата NULL -> unknown', 'accept', NULL, 'accept: строка принята', TRUE);
    EXCEPTION WHEN OTHERS THEN
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G2', 'итог 1, оплата NULL -> unknown', 'accept', NULL, 'reject: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Граница: итог 1, оплата 1 -> paid
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1, 0, 1, 1, 'paid', '2026-12-23 11:00:00+03', 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G3', 'итог 1, оплата 1 -> paid', 'accept', NULL, 'accept: строка принята', TRUE);
    EXCEPTION WHEN OTHERS THEN
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G3', 'итог 1, оплата 1 -> paid', 'accept', NULL, 'reject: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Граница, ИЗМЕНЕНО CHANGE-017: not_required с NULL-оплатой — теперь отклонение (оплата строго 0)
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (0, 0, 0, NULL, 'not_required', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G4', 'итог 0, оплата NULL -> not_required', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G4', 'итог 0, оплата NULL -> not_required', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G4', 'итог 0, оплата NULL -> not_required', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Граница: числа у верхней границы BIGINT, матрица соблюдается
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (9223372036854775807, 1, 9223372036854775806, 9223372036854775806, 'paid', '2026-12-23 11:00:00+03', 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G5', 'subtotal у INT8 MAX, paid=total', 'accept', NULL, 'accept: строка принята', TRUE);
    EXCEPTION WHEN OTHERS THEN
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G5', 'subtotal у INT8 MAX, paid=total', 'accept', NULL, 'reject: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Граница: статус в верхнем регистре отклоняется
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 1000, 'PAID', '2026-12-23 11:00:00+03', 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G6', 'статус PAID в верхнем регистре', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G6', 'статус PAID в верхнем регистре', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G6', 'статус PAID в верхнем регистре', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Граница: unknown при нулевом итоге (CHANGE-016)
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (0, 0, 0, NULL, 'unknown', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G7', 'unknown при нулевом итоге', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G7', 'unknown при нулевом итоге', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G7', 'unknown при нулевом итоге', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Граница: unpaid при нулевом итоге (CHANGE-016)
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (0, 0, 0, 0, 'unpaid', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G8', 'unpaid при нулевом итоге', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G8', 'unpaid при нулевом итоге', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G8', 'unpaid при нулевом итоге', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Граница, ИЗМЕНЕНО CHANGE-017: not_required с NULL-оплатой — теперь отклонение
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (0, 0, 0, NULL, 'not_required', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G9', 'not_required с NULL-оплатой', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G9', 'not_required с NULL-оплатой', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G9', 'not_required с NULL-оплатой', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Граница: минимальная частичная оплата (итог 2, оплата 1)
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (2, 0, 2, 1, 'partially_paid', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G10', 'итог 2, оплата 1 -> partially_paid', 'accept', NULL, 'accept: строка принята', TRUE);
    EXCEPTION WHEN OTHERS THEN
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('G10', 'итог 2, оплата 1 -> partially_paid', 'accept', NULL, 'reject: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- UPDATE: unpaid -> partially_paid одним оператором
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 0, 'unpaid', NULL, 'RUB');
        UPDATE pg_temp.tmp_payments
           SET paid_amount_minor = 500,
               payment_status = 'partially_paid';
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('U1', 'UPDATE unpaid -> partially_paid (500)', 'accept', NULL, 'accept: строка принята', TRUE);
    EXCEPTION WHEN OTHERS THEN
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('U1', 'UPDATE unpaid -> partially_paid (500)', 'accept', NULL, 'reject: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- UPDATE: unpaid -> paid без суммы отклоняется
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 0, 'unpaid', NULL, 'RUB');
        UPDATE pg_temp.tmp_payments
           SET paid_amount_minor = NULL,
               payment_status = 'paid';
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('U2', 'UPDATE unpaid -> paid с NULL-суммой', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('U2', 'UPDATE unpaid -> paid с NULL-суммой', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('U2', 'UPDATE unpaid -> paid с NULL-суммой', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- UPDATE: изменение суммы paid без смены статуса отклоняется (валидность после каждого оператора)
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 1000, 'paid', '2026-12-23 11:00:00+03', 'RUB');
        UPDATE pg_temp.tmp_payments
           SET paid_amount_minor = 900;
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('U3', 'UPDATE paid: сумма 900 без смены статуса', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('U3', 'UPDATE paid: сумма 900 без смены статуса', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('U3', 'UPDATE paid: сумма 900 без смены статуса', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- UPDATE (CHANGE-017 п. 2): unknown -> paid с заполнением paid_at одним оператором
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, NULL, 'unknown', NULL, 'RUB');
        UPDATE pg_temp.tmp_payments
           SET paid_amount_minor = 1000,
               payment_status = 'paid',
               paid_at = '2026-12-23 11:00:00+03';
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('U4', 'UPDATE unknown -> paid с paid_at', 'accept', NULL, 'accept: строка принята', TRUE);
    EXCEPTION WHEN OTHERS THEN
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('U4', 'UPDATE unknown -> paid с paid_at', 'accept', NULL, 'reject: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- paid_at: дата задним числом допустима (CHANGE-017 п. 5 — внесение задним числом)
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 1000, 'paid', '2015-06-01 09:30:00+03', 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('A1', 'paid с датой в прошлом', 'accept', NULL, 'accept: строка принята', TRUE);
    EXCEPTION WHEN OTHERS THEN
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('A1', 'paid с датой в прошлом', 'accept', NULL, 'reject: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- paid_at: paid без даты полного расчёта отклоняется (CHANGE-017 п. 2)
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 1000, 'paid', NULL, 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('A2', 'paid с NULL paid_at', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('A2', 'paid с NULL paid_at', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('A2', 'paid с NULL paid_at', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- paid_at: дата при unknown отклоняется
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, NULL, 'unknown', '2026-12-23 11:00:00+03', 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('A3', 'unknown с paid_at', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('A3', 'unknown с paid_at', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('A3', 'unknown с paid_at', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- paid_at: дата при unpaid отклоняется
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 0, 'unpaid', '2026-12-23 11:00:00+03', 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('A4', 'unpaid с paid_at', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('A4', 'unpaid с paid_at', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('A4', 'unpaid с paid_at', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- paid_at: дата при частичной оплате отклоняется (частичные платежи хранятся в visit_payments)
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 500, 'partially_paid', '2026-12-23 11:00:00+03', 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('A5', 'partially_paid с paid_at', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('A5', 'partially_paid с paid_at', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('A5', 'partially_paid с paid_at', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- paid_at: дата при not_required отклоняется
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (0, 0, 0, 0, 'not_required', '2026-12-23 11:00:00+03', 'RUB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('A6', 'not_required с paid_at', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('A6', 'not_required с paid_at', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('A6', 'not_required с paid_at', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Валюта: EUR принимается
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 1000, 'paid', '2026-12-23 11:00:00+03', 'EUR');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C1', 'валюта EUR', 'accept', NULL, 'accept: строка принята', TRUE);
    EXCEPTION WHEN OTHERS THEN
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C1', 'валюта EUR', 'accept', NULL, 'reject: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Валюта: USD принимается
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 1000, 'paid', '2026-12-23 11:00:00+03', 'USD');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C2', 'валюта USD', 'accept', NULL, 'accept: строка принята', TRUE);
    EXCEPTION WHEN OTHERS THEN
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C2', 'валюта USD', 'accept', NULL, 'reject: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Валюта: JPY принимается
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 1000, 'paid', '2026-12-23 11:00:00+03', 'JPY');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C3', 'валюта JPY', 'accept', NULL, 'accept: строка принята', TRUE);
    EXCEPTION WHEN OTHERS THEN
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C3', 'валюта JPY', 'accept', NULL, 'reject: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Валюта: ведущий пробел отклоняется
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 1000, 'paid', '2026-12-23 11:00:00+03', ' rub');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C4', 'валюта " rub"', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C4', 'валюта " rub"', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C4', 'валюта " rub"', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Валюта: кириллица отклоняется
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 1000, 'paid', '2026-12-23 11:00:00+03', 'РУБ');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C5', 'валюта РУБ', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C5', 'валюта РУБ', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C5', 'валюта РУБ', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Валюта: две буквы отклоняются
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 1000, 'paid', '2026-12-23 11:00:00+03', 'RU');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C6', 'валюта RU', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C6', 'валюта RU', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C6', 'валюта RU', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Валюта: четыре буквы отклоняются
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 1000, 'paid', '2026-12-23 11:00:00+03', 'RUBB');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C7', 'валюта RUBB', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C7', 'валюта RUBB', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C7', 'валюта RUBB', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Валюта: строчные буквы отклоняются
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 1000, 'paid', '2026-12-23 11:00:00+03', 'rub');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C8', 'валюта rub', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C8', 'валюта rub', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C8', 'валюта rub', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Валюта: пустая строка отклоняется
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 1000, 'paid', '2026-12-23 11:00:00+03', '');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C9', 'валюта пустая строка', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C9', 'валюта пустая строка', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C9', 'валюта пустая строка', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Валюта: хвостовой пробел отклоняется
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 1000, 'paid', '2026-12-23 11:00:00+03', 'RUB ');
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C10', 'валюта RUB с пробелом', 'reject', '23514', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23514' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C10', 'валюта RUB с пробелом', 'reject', '23514', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C10', 'валюта RUB с пробелом', 'reject', '23514', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Валюта: NULL отклоняется (NOT NULL)
DO $$
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at, currency_code)
VALUES (1000, 0, 1000, 1000, 'paid', '2026-12-23 11:00:00+03', NULL);
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C11', 'валюта NULL', 'reject', '23502', 'accept: строка принята', FALSE);
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = '23502' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C11', 'валюта NULL', 'reject', '23502', 'reject: ' || SQLSTATE || ': ' || SQLERRM, TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C11', 'валюта NULL', 'reject', '23502', 'wrong error: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
        END IF;
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- Валюта: DEFAULT RUB применяется при вставке без currency_code (CHANGE-017 п. 6)
DO $$
DECLARE v_cc text;
BEGIN
    BEGIN
        INSERT INTO pg_temp.tmp_payments
    (subtotal_amount_minor, discount_total_minor, total_amount_minor,
     paid_amount_minor, payment_status, paid_at)
VALUES (1000, 0, 1000, 1000, 'paid', '2026-12-23 11:00:00+03');
        SELECT currency_code INTO v_cc FROM pg_temp.tmp_payments;
        IF v_cc = 'RUB' THEN
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C12', 'валюта по умолчанию RUB', 'accept', NULL, 'accept: currency_code = RUB', TRUE);
        ELSE
            INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C12', 'валюта по умолчанию RUB', 'accept', NULL, 'accept, но currency_code = ' || coalesce(v_cc, 'NULL'), FALSE);
        END IF;
    EXCEPTION WHEN OTHERS THEN
        INSERT INTO pg_temp.tmp_payment_test_log VALUES ('C12', 'валюта по умолчанию RUB', 'accept', NULL, 'reject: ' || SQLSTATE || ': ' || SQLERRM, FALSE);
    END;
END $$;
DELETE FROM pg_temp.tmp_payments;

-- PostgreSQL принимает специальные значения времени. Они не обозначают момент платежа.
DO $$
DECLARE
    dt timestamptz;
    label text;
BEGIN
    FOREACH dt IN ARRAY ARRAY['infinity'::timestamptz, '-infinity'::timestamptz] LOOP
        label := CASE WHEN dt > now() THEN 'A7' ELSE 'A8' END;
        BEGIN
            INSERT INTO pg_temp.tmp_payments
                (subtotal_amount_minor, total_amount_minor, paid_amount_minor, payment_status, paid_at)
            VALUES (100, 100, 100, 'paid', dt);
            RAISE EXCEPTION 'Не отклонено значение paid_at %', dt;
        EXCEPTION WHEN check_violation THEN
            INSERT INTO pg_temp.tmp_payment_test_log
            VALUES (label, dt::text, 'reject', '23514', SQLSTATE, TRUE);
        END;
    END LOOP;
END $$;

-- Только чтение системного каталога. Тесты доступны роли без CREATE на public.
INSERT INTO pg_temp.tmp_payment_test_log
SELECT test_id, name, 'preserve', NULL, 'pg_temp',
       EXISTS (SELECT 1 FROM pg_catalog.pg_class c
               WHERE c.relnamespace = pg_my_temp_schema()
                 AND c.relname = name AND c.relpersistence = 't')
FROM (VALUES ('S1', 'tmp_payment_test_log'), ('S2', 'tmp_payments')) AS checks(test_id, name);

-- ==================== СВОДКА И FAIL-FAST ====================

SELECT
    count(*) AS tests_total,
    count(*) FILTER (WHERE ok AND expected = 'accept') AS accepted,
    count(*) FILTER (WHERE ok AND expected = 'reject') AS rejected,
    count(*) FILTER (WHERE ok AND expected = 'preserve') AS preserved,
    count(*) FILTER (WHERE NOT ok) AS failed
FROM pg_temp.tmp_payment_test_log;

SELECT test_id, scenario, expected, expected_code, actual
FROM pg_temp.tmp_payment_test_log
WHERE NOT ok
ORDER BY test_id;

-- Финальная проверка: любое расхождение прерывает скрипт ошибкой.
DO $$
DECLARE
    v_failed int;
    v_ids    text;
BEGIN
    SELECT count(*),
           coalesce(string_agg(test_id || ' (' || scenario || '): ожидалось ' || expected
                               || CASE WHEN expected_code IS NOT NULL THEN ' [' || expected_code || ']' ELSE '' END
                               || ', факт: ' || actual, '; '
                               ORDER BY test_id), 'нет')
      INTO v_failed, v_ids
      FROM pg_temp.tmp_payment_test_log
     WHERE NOT ok;

    IF (SELECT count(*) <> 65 OR count(DISTINCT test_id) <> 65 FROM pg_temp.tmp_payment_test_log) THEN
        RAISE EXCEPTION 'Ожидалось 65 разных тестов';
    END IF;
    IF v_failed > 0 THEN
        RAISE EXCEPTION 'МАТРИЦА ОПЛАТЫ: провалено тестов: % -> %', v_failed, v_ids;
    END IF;
    RAISE NOTICE 'МАТРИЦА ОПЛАТЫ: все % тестов пройдены, ограничений не нарушено',
        (SELECT count(*) FROM pg_temp.tmp_payment_test_log);
END $$;
