-- Эпизод 69, пример. SQL на живом PostgreSQL не запускался: проверьте на тестовой базе.
-- Выполняется только при первом запуске пустой базы.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE managers (
  chat_id bigint PRIMARY KEY,                 -- номер личного чата менеджера с ботом
  name    text NOT NULL,
  active  boolean NOT NULL DEFAULT true
);

CREATE TABLE clients (
  chat_id bigint PRIMARY KEY,                 -- прораб или клиент; чужим бот не отвечает
  name    text NOT NULL,
  active  boolean NOT NULL DEFAULT true
);

-- Замените номера на свои.
-- INSERT INTO managers (chat_id, name) VALUES (111111111, 'Менеджер');
-- INSERT INTO clients  (chat_id, name) VALUES (222222222, 'Прораб, объект 1');

CREATE TABLE catalog (
  sku       text PRIMARY KEY CHECK (sku ~ '^[A-Za-z0-9._-]{1,40}$'),
  name      text NOT NULL,
  unit      text NOT NULL DEFAULT '',
  price     numeric(12,2) NOT NULL CHECK (price > 0),
  embedding vector(1024),                     -- размерность bge-m3
  active    boolean NOT NULL DEFAULT true
);
CREATE INDEX catalog_embedding ON catalog USING hnsw (embedding vector_cosine_ops);

CREATE TABLE synonyms (
  slang text NOT NULL,                        -- уже нормализованное слово: «ротбанд», «клопы»
  sku   text NOT NULL REFERENCES catalog ON DELETE CASCADE,
  PRIMARY KEY (slang, sku)
);

CREATE TABLE requests (
  id          bigserial PRIMARY KEY,
  client_chat bigint NOT NULL REFERENCES clients,
  kind        text NOT NULL CHECK (kind IN ('photo', 'voice', 'text')),
  status      text NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'review', 'unreadable', 'sent', 'cancelled')),
  source_text text NOT NULL DEFAULT '',
  note        text NOT NULL DEFAULT '',
  created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE lines (
  request_id   bigint NOT NULL REFERENCES requests ON DELETE CASCADE,
  no           integer NOT NULL,
  raw          text NOT NULL,
  qty          numeric,
  unit         text NOT NULL DEFAULT '',
  sku          text REFERENCES catalog,
  name         text,
  list_unit    text,
  price        numeric(12,2),                 -- цена на момент разбора
  method       text NOT NULL DEFAULT 'none',
  status       text NOT NULL CHECK (status IN ('ok', 'amber', 'accepted', 'dropped')),
  reasons      jsonb NOT NULL DEFAULT '[]',
  alternatives jsonb NOT NULL DEFAULT '[]',
  PRIMARY KEY (request_id, no)
);

CREATE TABLE actions (
  id         bigserial PRIMARY KEY,
  request_id bigint NOT NULL REFERENCES requests ON DELETE CASCADE,
  line_no    integer,
  chat_id    bigint NOT NULL,
  action     text NOT NULL,
  detail     text NOT NULL DEFAULT '',
  at         timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE processed_updates (
  update_id bigint PRIMARY KEY,
  seen_at   timestamptz NOT NULL DEFAULT now()
);

CREATE FUNCTION say(p_chat bigint, p_text text) RETURNS jsonb LANGUAGE sql AS $$
  SELECT jsonb_build_object('event', 'none', 'replies', jsonb_build_array(jsonb_build_object('chat_id', p_chat, 'text', p_text)));
$$;

CREATE FUNCTION request_state(p_request bigint, p_event text) RETURNS jsonb LANGUAGE sql AS $$
  SELECT jsonb_build_object(
    'event', p_event, 'request_id', r.id, 'status', r.status, 'client_chat', r.client_chat, 'client_name', c.name,
    'source_text', r.source_text, 'note', r.note,
    'managers', COALESCE((SELECT jsonb_agg(m.chat_id ORDER BY m.chat_id) FROM managers m WHERE m.active), '[]'::jsonb),
    'lines', COALESCE((SELECT jsonb_agg(jsonb_build_object(
        'no', l.no, 'raw', l.raw, 'qty', l.qty::text, 'unit', l.unit, 'sku', l.sku, 'name', l.name, 'list_unit', l.list_unit,
        'price', l.price::text, 'method', l.method, 'status', l.status, 'reasons', l.reasons, 'alternatives', l.alternatives)
        ORDER BY l.no) FROM lines l WHERE l.request_id = r.id), '[]'::jsonb))
  FROM requests r JOIN clients c ON c.chat_id = r.client_chat WHERE r.id = p_request;
$$;

-- Входящее сообщение. next = 'intake' для заявки клиента.
CREATE FUNCTION handle_message(p_chat bigint, p_update bigint, p_kind text, p_text text)
RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE
  is_manager boolean := EXISTS (SELECT 1 FROM managers WHERE chat_id = p_chat AND active);
  is_client  boolean := EXISTS (SELECT 1 FROM clients  WHERE chat_id = p_chat AND active);
  rid bigint;
  f   text[];
BEGIN
  IF NOT (is_manager OR is_client) THEN
    RETURN jsonb_build_object('event', 'none');          -- чужим бот не отвечает
  END IF;
  INSERT INTO processed_updates (update_id) VALUES (p_update) ON CONFLICT DO NOTHING;
  IF NOT FOUND THEN
    RETURN jsonb_build_object('event', 'none');
  END IF;

  IF is_manager AND p_kind = 'fix' THEN
    f := regexp_match(p_text, '^(\d{1,15}) (\d{1,3}) ([A-Za-z0-9._-]{1,40}) (\d{1,7}([.,]\d{1,2})?)$');
    IF f IS NULL THEN
      RETURN say(p_chat, 'Формат: /fix ЗАЯВКА СТРОКА АРТИКУЛ КОЛИЧЕСТВО');
    END IF;
    RETURN fix_line(p_chat, f[1]::bigint, f[2]::int, f[3], replace(f[4], ',', '.')::numeric);
  END IF;

  IF p_kind NOT IN ('photo', 'voice', 'text') OR NOT is_client THEN
    RETURN say(p_chat, CASE WHEN is_client
      THEN 'Пришлите фото списка, голосовое или текст заявки.'
      ELSE 'Менеджеру: решения принимаются кнопками под заявкой или командой /fix.' END);
  END IF;

  IF (SELECT count(*) FROM requests WHERE client_chat = p_chat AND created_at > now() - interval '1 hour') >= 20 THEN
    RETURN say(p_chat, 'Слишком много заявок за час. Позвоните менеджеру.');
  END IF;
  INSERT INTO requests (client_chat, kind) VALUES (p_chat, p_kind) RETURNING id INTO rid;
  RETURN say(p_chat, format('Заявка №%s принята. Смету пришлем после проверки менеджером.', rid))
         || jsonb_build_object('next', 'intake', 'request_id', rid);
END $$;

-- Кандидаты по каждой строке: словарь синонимов и три ближайших вектора.
CREATE FUNCTION find_candidates(p_lines jsonb) RETURNS jsonb LANGUAGE sql AS $$
  SELECT COALESCE(jsonb_agg(jsonb_build_object(
    'no', (l->>'no')::int,
    'synonym', COALESCE((SELECT jsonb_agg(jsonb_build_object('sku', c.sku, 'name', c.name, 'unit', c.unit, 'price', c.price::text) ORDER BY c.sku)
                FROM synonyms s JOIN catalog c ON c.sku = s.sku AND c.active WHERE s.slang = l->>'key'), '[]'::jsonb),
    'vector', CASE WHEN jsonb_typeof(l->'embedding') = 'array' THEN COALESCE((
                SELECT jsonb_agg(to_jsonb(v) ORDER BY v.distance) FROM (
                  SELECT c.sku, c.name, c.unit, c.price::text AS price, c.embedding <=> (l->>'embedding')::vector AS distance
                  FROM catalog c WHERE c.active AND c.embedding IS NOT NULL
                  ORDER BY c.embedding <=> (l->>'embedding')::vector LIMIT 3) v), '[]'::jsonb)
              ELSE '[]'::jsonb END)), '[]'::jsonb)
  FROM jsonb_array_elements(p_lines) l;
$$;

CREATE FUNCTION save_lines(p_request bigint, p_lines jsonb, p_source text, p_note text)
RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE
  r requests%ROWTYPE;
  n int := jsonb_array_length(COALESCE(p_lines, '[]'::jsonb));
BEGIN
  SELECT * INTO r FROM requests WHERE id = p_request FOR UPDATE;
  IF r.id IS NULL OR r.status <> 'new' THEN
    RETURN jsonb_build_object('event', 'none');
  END IF;
  INSERT INTO lines (request_id, no, raw, qty, unit, sku, name, list_unit, price, method, status, reasons, alternatives)
  SELECT p_request, (l->>'no')::int, l->>'raw', (l->>'qty')::numeric, COALESCE(l->>'unit', ''), l->>'sku', l->>'name',
         l->>'list_unit', (l->>'price')::numeric, l->>'method', l->>'status', l->'reasons', l->'alternatives'
  FROM jsonb_array_elements(COALESCE(p_lines, '[]'::jsonb)) l
  WHERE l->>'status' IN ('ok', 'amber');           -- разбор не может сам поставить accepted
  UPDATE requests SET status = CASE WHEN n = 0 THEN 'unreadable' ELSE 'review' END,
                      source_text = COALESCE(p_source, ''), note = COALESCE(p_note, '') WHERE id = p_request;
  RETURN request_state(p_request, CASE WHEN n = 0 THEN 'unreadable' ELSE 'card' END);
END $$;

-- Кнопки менеджера. Заявка блокируется на время решения, поэтому двойное нажатие не отправит смету дважды.
CREATE FUNCTION decide(p_chat bigint, p_request bigint, p_line int, p_action text)
RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE
  r requests%ROWTYPE;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM managers WHERE chat_id = p_chat AND active) THEN
    RETURN jsonb_build_object('event', 'none');
  END IF;
  SELECT * INTO r FROM requests WHERE id = p_request FOR UPDATE;
  IF r.id IS NULL OR r.status NOT IN ('review', 'unreadable') THEN
    RETURN say(p_chat, 'Эта заявка уже закрыта.');
  END IF;

  IF p_action = 'cancel' THEN
    UPDATE requests SET status = 'cancelled' WHERE id = p_request;
    INSERT INTO actions (request_id, chat_id, action) VALUES (p_request, p_chat, 'cancel');
    RETURN request_state(p_request, 'cancelled');
  END IF;
  IF r.status <> 'review' THEN
    RETURN say(p_chat, 'У этой заявки нет строк для решения.');
  END IF;

  IF p_action = 'ok' THEN
    UPDATE lines SET status = 'accepted' WHERE request_id = p_request AND no = p_line AND status = 'amber'
      AND sku IS NOT NULL AND qty > 0 AND price > 0;
  ELSIF p_action = 'drop' THEN
    UPDATE lines SET status = 'dropped' WHERE request_id = p_request AND no = p_line AND status <> 'dropped';
  ELSIF p_action = 'send' THEN
    IF EXISTS (SELECT 1 FROM lines WHERE request_id = p_request AND status = 'amber')
       OR NOT EXISTS (SELECT 1 FROM lines WHERE request_id = p_request AND status IN ('ok', 'accepted')) THEN
      RETURN say(p_chat, 'Смета не отправлена: есть нерешенные строки или не осталось ни одной.');
    END IF;
    UPDATE requests SET status = 'sent' WHERE id = p_request;
    INSERT INTO actions (request_id, chat_id, action) VALUES (p_request, p_chat, 'send');
    RETURN request_state(p_request, 'sent');
  ELSE
    RETURN jsonb_build_object('event', 'none');
  END IF;
  IF NOT FOUND THEN
    RETURN say(p_chat, 'Строка уже решена или ее нельзя принять без артикула и количества.');
  END IF;
  INSERT INTO actions (request_id, line_no, chat_id, action) VALUES (p_request, p_line, p_chat, p_action);
  RETURN request_state(p_request, 'card');
END $$;

-- Ручная правка строки: артикул из каталога и количество. Цена берется из прайса.
CREATE FUNCTION fix_line(p_chat bigint, p_request bigint, p_line int, p_sku text, p_qty numeric)
RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE
  r requests%ROWTYPE;
  c catalog%ROWTYPE;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM managers WHERE chat_id = p_chat AND active) THEN
    RETURN jsonb_build_object('event', 'none');
  END IF;
  SELECT * INTO r FROM requests WHERE id = p_request FOR UPDATE;
  IF r.id IS NULL OR r.status <> 'review' THEN
    RETURN say(p_chat, 'Эта заявка не ждет правок.');
  END IF;
  SELECT * INTO c FROM catalog WHERE sku = p_sku AND active;
  IF c.sku IS NULL THEN
    RETURN say(p_chat, format('Артикула %s нет в каталоге.', p_sku));
  END IF;
  IF p_qty IS NULL OR p_qty <= 0 THEN
    RETURN say(p_chat, 'Количество должно быть больше нуля.');
  END IF;
  UPDATE lines SET sku = c.sku, name = c.name, list_unit = c.unit, price = c.price, qty = p_qty,
                   method = 'manual', status = 'accepted', reasons = '[]', alternatives = '[]'
   WHERE request_id = p_request AND no = p_line;
  IF NOT FOUND THEN
    RETURN say(p_chat, 'Такой строки нет.');
  END IF;
  INSERT INTO actions (request_id, line_no, chat_id, action, detail)
  VALUES (p_request, p_line, p_chat, 'fix', format('%s x %s', c.sku, p_qty));
  RETURN request_state(p_request, 'card');
END $$;
