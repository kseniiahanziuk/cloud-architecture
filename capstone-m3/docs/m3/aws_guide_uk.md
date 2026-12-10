# M3 у AWS Learner Lab: покроковий гайд (консоль AWS + CloudShell, без локального терміналу)

Цей гайд розгортає Milestone 3 (реплікація) і проводить усі перевірки, потрібні для захисту. Усе робиться в браузері: у консолі AWS, у CloudShell і в терміналі Session Manager на bench-хості (це теж сторінка консолі AWS). Локальний термінал не потрібен; на Mac знадобиться лише Finder, щоб зібрати архів.

Де що відбувається:

| Позначка | Що це | Як відкрити |
|---|---|---|
| **[Консоль]** | веб-консоль AWS, регіон `us-east-1` (N. Virginia) | Learner Lab → `AWS` (зелена крапка) |
| **[CloudShell]** | термінал у браузері з правами `voclabs`; AWS CLI, Python і `cfn-lint` уже встановлені | іконка `>_` у верхній панелі консолі або пошук `CloudShell` |
| **[Bench]** | термінал Session Manager на інстансі `capstone-bench` усередині VPC; тільки звідси видно координатор | EC2 → Instances → `capstone-bench` → Connect → Session Manager → Connect |

Що зберігати як докази: у кожному кроці є рядок «Скріншот» або «Зберегти». Назви файлів збігаються з таблицею `docs/m3/aws_checks.md`, куди потім вписуються результати. Текстовий вивід команд на bench-хості складається в S3 (функція `save`, крок 7), а в кроці 10 все завантажується одним архівом.

Орієнтовний час: розгортання 15–20 хвилин, перевірки 40–60 хвилин, бенчмарк 30–45 хвилин. Learner Lab-сесія триває 4 години, тож усе можна зробити за одну сесію; перевірку 10 (нова сесія) — на початку наступної.

---

## 0. Що має бути перед початком

- Гілка `lab-3` у локальному репозиторії (`/Users/mac/PycharmProjects/cloud-architecture`) з папками `capstone-m1`, `capstone-m2`, `capstone-m3`.
- Мережевий стек `capstone-network` з M1 і стек `capstone-artifacts` з M2 (якщо їх немає, `deploy.sh` створить обидва).
- У бакеті артефактів є `kvstore-ycsb.jar` з M2 (`releases/m2-v1/kvstore-ycsb.jar`). Скрипт сам скопіює його в реліз M3. Якщо бакет порожній, jar треба завантажити окремо (крок 3, пункт 5).

---

## 1. Зібрати архів з кодом (Finder, без терміналу)

1. У Finder відкрийте `/Users/mac/PycharmProjects/cloud-architecture`.
2. Виділіть три папки: `capstone-m1`, `capstone-m2`, `capstone-m3` (клік, потім Cmd+клік по двох інших).
3. Правою кнопкою → **Compress 3 Items** (укр. «Стиснути 3 об'єкти»). З'явиться `Archive.zip`.
4. Перейменуйте його на `m3.zip`.

`capstone-m2` потрібна через базовий бенчмарк M2 (`capstone-m2/bench/raw/...`), з яким порівнюється M3. Папка `.git` в архів не потрапляє, і так має бути.

Альтернатива, якщо гілку `lab-3` вже запушено: GitHub → репозиторій → перемкнути гілку на `lab-3` → **Code → Download ZIP**. Тоді в CloudShell після розпакування буде зайва верхня папка `cloud-architecture-lab-3/`, і команди треба виконувати з неї.

---

## 2. Запустити лабораторію і відкрити консоль

1. AWS Academy → курс → Learner Lab → **Start Lab**. Дочекайтеся зеленої крапки біля `AWS`.
2. Натисніть `AWS`, щоб відкрити консоль.
3. **[Консоль]** Праворуч угорі перевірте регіон: **N. Virginia (us-east-1)**.
4. **[Консоль]** EC2 → **Instances**. Порахуйте всі інстанси в будь-якому стані, крім `terminated`. Learner Lab дозволяє 9 разом зі зупиненими, а M3 потребує 8. Якщо стоїть стек M2 (`capstone-coordinator`, `capstone-shard-a`, `capstone-shard-b`, `capstone-bench`), його приберемо в кроці 4.

---

## 3. Підготувати CloudShell

1. **[Консоль]** Відкрийте CloudShell (іконка `>_` у верхній панелі). Перший запуск триває до хвилини.
2. **[CloudShell]** **Actions → Upload file** → виберіть `m3.zip` → Upload. Файл ляже в `/home/cloudshell-user/m3.zip`.
3. **[CloudShell]** Розпакуйте і перевірте, хто ви і де:

   ```bash
   mkdir -p ~/m3 && cd ~/m3 && unzip -q -o ~/m3.zip && ls
   aws sts get-caller-identity --query Arn --output text   # має бути .../assumed-role/voclabs/...
   echo $AWS_REGION                                        # має бути us-east-1
   python3 --version
   ```

   Очікування: `ls` показує `capstone-m1  capstone-m2  capstone-m3` (і, можливо, `__MACOSX`, це нормально).

4. **[CloudShell]** Тести і лінтер шаблонів. CloudShell працює на Amazon Linux 2023 з тим самим Python, що й вузли, тож тести тут заодно перевіряють сумісність коду з Python 3.9:

   ```bash
   cd ~/m3/capstone-m3/app && python3 -m unittest discover -s tests 2>&1 | tail -n 4; cd ~/m3
   cfn-lint --non-zero-exit-code error capstone-m3/iac/app.yaml capstone-m3/iac/artifacts.yaml capstone-m1/iac/network.yaml && echo "cfn-lint: OK"
   ```

   Очікування: `Ran 111 tests` і `OK` або `OK (skipped=1)` (тест, що звіряє маршрути з `openapi.yaml`, пропускається, якщо в CloudShell немає PyYAML), і `cfn-lint: OK`. Під час тестів у вивід потрапляють попередження про зупинені вузли, це очікувано.
   Скріншот: `images/M3-00-tests-and-lint.png` (останні рядки обох команд).

   Якщо `cfn-lint` не знайдено: `pip3 install --user cfn-lint` і повторити.

5. Лише якщо в бакеті немає jar з M2. **[CloudShell]** Перевірка:

   ```bash
   BUCKET=$(aws cloudformation list-exports --query "Exports[?Name=='capstone-ArtifactBucket'].Value" --output text)
   echo $BUCKET; aws s3 ls s3://$BUCKET/releases/ --recursive | grep kvstore-ycsb.jar
   ```

   Якщо `echo $BUCKET` надрукував порожній рядок, стека `capstone-artifacts` немає (наприклад, його видалили наприкінці M2). Це не помилка: `deploy.sh` створить бакет заново, але jar у ньому не буде, тож його треба передати скрипту.

   Якщо рядків з `kvstore-ycsb.jar` немає (або бакета немає): GitHub → Actions → останній зелений запуск `m2-pipeline` або `m3-pipeline` → внизу **Artifacts** → `ycsb-binding` (завантажиться zip) → розпакуйте у Finder → **[CloudShell]** Actions → Upload file → `kvstore-ycsb.jar`. Тоді в кроці 5 команда буде з другим аргументом `~/kvstore-ycsb.jar`.

   Якщо CloudShell пише `File /home/cloudshell-user/kvstore-ycsb.jar already exists ... will not be overwritten`, jar лишився з M2. Перевірте, що це справжній біндинг, і використовуйте його:

   ```bash
   ls -l ~/kvstore-ycsb.jar && unzip -l ~/kvstore-ycsb.jar | grep KvStoreClient
   ```

   Має бути рядок `capstone/ycsb/KvStoreClient.class`. Щоб завантажити новий файл, спершу видаліть старий (`rm ~/kvstore-ycsb.jar`) і повторіть Upload file.

---

## 4. Видалити стек M2 (консоль)

Стек M3 має 8 інстансів, M2 — 4. Оновити M2 на місці не вийде: CloudFormation спершу створить нові інстанси, і їх стане більше за 9. Дані M2 були в пам'яті, тож нічого не втрачається. `deploy.sh` перевіряє це сам і зупиниться з підказкою, якщо стек M2 ще є.

1. **[Консоль]** CloudFormation → **Stacks** → виберіть `capstone-app`.
2. Вкладка **Outputs**: якщо там є `Milestone = m3`, це вже стек M3 і видаляти його не треба, переходьте до кроку 5. Якщо `Milestone` немає, це стек M2.
3. **Delete** → **Delete**. Статус стане `DELETE_IN_PROGRESS`, за 2–4 хвилини стек зникне зі списку (або фільтр **Deleted** покаже `DELETE_COMPLETE`).
4. **[Консоль]** EC2 → Instances: інстанси M2 у стані `terminated` або зникли.

Не видаляйте `capstone-network` і `capstone-artifacts`: вони потрібні M3.

Скріншот: `images/M3-01a-m2-stack-deleted.png` (список стеків без `capstone-app` або з `DELETE_COMPLETE`).

---

## 5. Розгорнути M3 (CloudShell)

1. **[CloudShell]**

   ```bash
   cd ~/m3
   bash capstone-m3/scripts/deploy.sh m3-v1 2>&1 | tee ~/m3/deploy-m3-v1.txt
   ```

   Якщо в кроці 3.5 ви завантажували jar: `bash capstone-m3/scripts/deploy.sh m3-v1 ~/kvstore-ycsb.jar 2>&1 | tee ~/m3/deploy-m3-v1.txt`.

2. Що відбувається і скільки чекати:
   - `capstone-network`, `capstone-artifacts`: `No changes to deploy` (секунди);
   - завантаження релізу в `s3://capstone-artifacts-<акаунт>/releases/m3-v1/`, копіювання jar з M2;
   - створення `capstone-app` (3–5 хвилин): 8 інстансів, security groups, launch template;
   - очікування: кожні 15 с рядок `HH:MM:SS waiting for: ...`. Вузли завантажують реліз, запускаються, репліки реєструються в координаторі. Типові причини очікування в рядку: `no status file yet` (вузол ще завантажується), `shard-a: 2/3 replicas up`, `catching up with its leader`.
   - Кінець: рядок `all nodes on m3-v1` і `coordinator (inside the VPC): http://10.20.10.x:8080`.

   Не закривайте вкладку CloudShell, поки скрипт працює: CloudShell завершує неактивну сесію приблизно через 20–30 хвилин бездіяльності.

3. Скріншот: `images/M3-01b-deploy-end.png` (останні 10–15 рядків з `all nodes on m3-v1`).
   Зберегти: файл `~/m3/deploy-m3-v1.txt` (завантажиться в кроці 10).

Якщо скрипт завершився помилкою, дивіться розділ «Якщо щось пішло не так» наприкінці.

---

## 6. Перевірити інфраструктуру в консолі (перевірка 1)

1. **[Консоль]** CloudFormation → `capstone-app`:
   - вкладка **Outputs**: `Milestone = m3`, `Quorum = N=3 W=2 R=2`, `NodeNames` з вісьмома іменами. Скріншот: `images/M3-01c-stack-outputs.png`;
   - вкладка **Resources**: 16 ресурсів у `CREATE_COMPLETE`, серед них `ShardA1` … `ShardB3` і `ShardFromShards`. Скріншот: `images/M3-01d-stack-resources.png`.
2. **[Консоль]** EC2 → Instances. Щоб бачити зону: шестерня (Preferences) праворуч над таблицею → увімкнути колонки **Availability Zone**, **Private IPv4 address**, **Public IPv4 address** → Confirm. Фільтр: `Name = capstone-*`.
   Очікування: 8 інстансів `Running`; у `us-east-1a`: coordinator, shard-a-1, shard-a-3, shard-b-2, bench; у `us-east-1b`: shard-a-2, shard-b-1, shard-b-3. Публічна IP лише в `capstone-bench`.
   Скріншот: `images/M3-01e-instances-az.png`.
3. **[Консоль]** EC2 → Security Groups → `capstone-sg-shard` → **Inbound rules**: два правила TCP 8081, джерела `capstone-sg-coordinator` і `capstone-sg-shard` (сама на себе, для реплікації).
   Скріншот: `images/M3-01f-sg-shard.png`.
4. **[Консоль]** EC2 → `capstone-shard-a-2` → вкладка **Tags**: `KvReplicaId = shard-a-2`, `KvReplicaRole = follower`, `KvLeaderUrl = http://<IP shard-a-1>:8081`, `KvWriteQuorum = 2`, `KvReadQuorum = 2`. Порівняйте IP у `KvLeaderUrl` з Private IPv4 інстансу `capstone-shard-a-1`.
   Скріншот: `images/M3-01g-follower-tags.png`.
5. **[Консоль]** S3 → `capstone-artifacts-<акаунт>` → папка `status/` → `shard-a-1.json` → **Open**. У JSON: `"version": "m3-v1"`, `"healthy": true`, у `health.replication`: `"role": "leader"`, `follower_positions` з `shard-a-2` і `shard-a-3`.
   Скріншот: `images/M3-01h-status-leader.png`. Поруч лежить `shard-a-1.log` з останніми рядками журналу вузла; він знадобиться, якщо щось не запуститься.

---

## 7. Підключитися до bench-хоста і підготувати змінні (Session Manager)

1. **[Консоль]** EC2 → Instances → `capstone-bench` → **Connect** → вкладка **Session Manager** → **Connect**. Відкриється вкладка з терміналом. Якщо кнопка неактивна, зачекайте 2–3 хвилини після запуску інстансу і оновіть сторінку.
2. **[Bench]** Виконайте один раз на кожну нову сесію Session Manager:

   ```bash
   sudo -i
   . /etc/profile.d/kvstore.sh
   K="python3 /opt/kvstore/current/scripts/kvctl.py"
   C=$KV_COORDINATOR_URL
   save() { tee "/tmp/$1"; aws s3 cp --quiet "/tmp/$1" "s3://$KV_BUCKET/evidence/$1"; }
   echo "coordinator $C, release $KV_VERSION, bucket $KV_BUCKET"
   ```

   `save <файл>` показує вивід на екрані і кладе копію в `s3://<бакет>/evidence/<файл>`. Так докази не треба копіювати з вікна вручну.

---

## 8. Перевірки реплікації (bench-хост + консоль EC2)

### Перевірка 2. Шість реплік зареєстровані

**[Bench]**

```bash
$K status | save status-initial.txt
```

Очікування: `N=3 W=2 R=2`, шість рядків; `shard-a-1` і `shard-b-1` з роллю `leader`, решта `follower`; усі `up`; у нотатках лідера `followers shard-a-2@0, shard-a-3@0`.
Скріншот: `images/M3-02-status-initial.png`.

### Перевірка 3. Запис доходить до всіх реплік, версії однакові

**[Bench]**

```bash
/opt/kvstore/current/scripts/smoke_test.sh $C | save smoke.txt
$K fill demo 300 | save fill.txt
sleep 6
$K status | save status-after-fill.txt
$K divergence | save divergence-after-fill.txt
curl -s -i -X PUT "$C/tables/demo/items/k007" -H 'Content-Type: application/json' -d '{"attributes":{"value":"v1-k007"}}' | save put-with-version.txt
```

Очікування:
- `smoke_test.sh`: усі рядки `ok`;
- `fill`: `PUT 300 keys ...: 201: 300`;
- `status`: у кожного шарда три однакові `last_v` (статус приходить з heartbeat кожні 5 с; якщо значення ще різняться на 1–2, повторіть `$K status` через кілька секунд), `items` сумарно 300 по двох шардах;
- `divergence`: для кожного фоловера `same data as shard-x-1 (2 requests)`;
- `put-with-version.txt`: заголовок `X-Kv-Version: <число>`.

Скріншот: `images/M3-03-status-after-fill.png` (вивід `status` і `divergence`).

### Перевірка 4. Читання розподіляються по всіх репліках

**[Bench]**

```bash
for i in 1 2 3; do $K check demo 300; done | save check-3x.txt
$K status | save reads-spread.txt
curl -s $C/cluster/quorum | python3 -m json.tool | save quorum.txt
```

Очікування: тричі `GET 300 keys: 200: 300; wrong values: 0`; у колонці `reads` три репліки кожного шарда мають близькі числа (при R = 2 кожна відповідає приблизно на дві третини читань свого шарда); у `quorum.txt` поле `asked` показує те саме, `failed` порожнє.
Скріншот: `images/M3-04-reads-spread.png`.

### Перевірка 5. Один фоловер зупинено

1. **[Bench]** Запам'ятайте версію лідера shard-a до зупинки:

   ```bash
   $K status | save before-stop-a2.txt
   ```

   Запишіть `last_v` рядка `shard-a-1` (далі L1).

2. **[Консоль]** EC2 → Instances → виділіть `capstone-shard-a-2` → **Instance state → Stop instance** → **Stop**. Дочекайтеся `Stopped` (≈1 хв).
   Скріншот: `images/M3-05a-a2-stopped.png`.
3. **[Bench]**

   ```bash
   $K fill demo 300 --value v2 | save fill-v2-a2-down.txt
   $K check demo 300 --value v2 | save check-v2-a2-down.txt
   sleep 15
   $K status | save status-a2-down.txt
   ```

   Очікування: `fill` — `200: 300` (ключі вже існували, тому 200, а не 201), `check` — `200: 300; wrong values: 0`. У `status`: `shard-a-2` у стані `stale`, у лідера `unconfirmed writes 0`. У нотатках лідера позиція `shard-a-2@...` застигла на старому значенні, `shard-a-3` іде разом з лідером. Запишіть `last_v` лідера `shard-a-1` (далі L2).
   Скріншот: `images/M3-05b-status-a2-down.png`.

### Перевірка 6. Перезапущений фоловер отримує лише пропущене

1. **[Консоль]** Виділіть `capstone-shard-a-2` → **Instance state → Start instance**. Дочекайтеся `Running` і ще ≈1–2 хвилини (завантаження і старт сервісу).
2. **[Bench]**

   ```bash
   $K status | save status-a2-back.txt
   ```

   Очікування: `shard-a-2` знову `up`, його `last_v` дорівнює `last_v` лідера, а в нотатках `received N since start`, де N = L2 − L1 (якщо між кроками не було інших записів у shard-a). Це і є доказ, що репліка після рестарту підтягнула тільки пропущений діапазон журналу, а не весь журнал.
   Скріншот: `images/M3-06-a2-back.png`. Запишіть L1, L2 і N у `aws_checks.md`.

### Перевірка 7. Обидва фоловери shard-a зупинено (W не досягається)

1. **[Bench]** Знайдіть по одному ключу кожного шарда в окремій таблиці `outage` (щоб не зіпсувати значення в `demo` для перевірки 9):

   ```bash
   $K keys-on shard-a outage 1
   $K keys-on shard-b outage 1
   ```

   Підставте отримані ключі:

   ```bash
   A=k000   # ключ з першої команди
   B=k001   # ключ з другої команди
   $K write outage $A before | save outage-a-before.txt
   ```

2. **[Консоль]** Виділіть `capstone-shard-a-2` і `capstone-shard-a-3` → **Instance state → Stop instance** → **Stop**. Дочекайтеся `Stopped` в обох.
3. **[Bench]**

   ```bash
   { time $K write outage $A during-outage; } 2>&1 | save write-a-both-down.txt
   curl -s -i "$C/tables/outage/items/$A" | save read-a-both-down.txt
   $K write outage $B other-shard | save write-b-ok.txt
   ```

   Очікування:
   - перший запис: `503`, тіло з `"code":"WRITE_NOT_CONFIRMED"` і номером `version`, час `real` близько 1 с (таймаут підтвердження лідера);
   - читання: `HTTP/1.1 503`, `"code":"QUORUM_NOT_REACHED"` (з трьох реплік відповідає одна, а потрібно R = 2);
   - запис у shard-b: `201` або `200`, інший шард не зачеплено.

   Скріншот: `images/M3-07a-both-followers-down.png`.

4. **[Консоль]** Запустіть обидва (`Start instance`), дочекайтеся `Running` і ще 1–2 хвилини.
5. **[Bench]**

   ```bash
   $K status | save status-after-a-outage.txt
   curl -s "$C/tables/outage/items/$A" | save read-a-after.txt
   ```

   Очікування: значення `during-outage`. Запис, на який клієнт отримав 503 («результат невідомий»), лишився в журналі лідера і дійшов до фоловерів, щойно вони повернулися. Саме тому 503 тут означає «можливо записано», а не «не записано».
   Скріншот: `images/M3-07b-unconfirmed-write-appeared.png`.

### Перевірка 8. Лідер shard-b зупинено

1. **[Консоль]** Зупиніть `capstone-shard-b-1`, дочекайтеся `Stopped`.
2. **[Bench]**

   ```bash
   curl -s -i "$C/tables/outage/items/$B" | save read-b-leader-down.txt
   $K write outage $B leader-down | save write-b-leader-down.txt
   $K write outage $A shard-a-still-ok | save write-a-ok.txt
   ```

   Очікування: читання shard-b — `200` (обидва фоловери відповідають, кворум R = 2 є); запис у shard-b — `503` з `REPLICA_UNAVAILABLE` (лідер недоступний, failover у M3 немає); запис у shard-a — успішний.
   Скріншот: `images/M3-08-leader-down.png`.
3. **[Консоль]** Запустіть `capstone-shard-b-1`, зачекайте 1–2 хвилини. **[Bench]** `$K status | save status-after-b-leader.txt`: усі шість `up`, у трьох реплік кожного шарда однакові `last_v`. Між шардами `last_v` різняться, і так має бути: версія — це позиція в журналі свого шарда, у кожного шарда свій лічильник (ADR 0011).

### Перевірка 9. Дані переживають перезавантаження всіх вузлів

1. **[Bench]** `$K status | save before-reboot.txt`
2. **[Консоль]** EC2 → Instances → виділіть 7 інстансів: `capstone-coordinator` і шість `capstone-shard-*` (bench не чіпайте, інакше обірветься сесія) → **Instance state → Reboot instance** → **Reboot**.
3. Зачекайте 2–3 хвилини. **[Bench]**

   ```bash
   $K status | save after-reboot.txt
   $K check demo 300 --value v2 | save check-after-reboot.txt
   curl -s "$C/tables" | save tables-after-reboot.txt
   ```

   Очікування: у `after-reboot.txt` ті самі `last_v`, що в `before-reboot.txt`; у нотатках фоловерів `received 0 since start` (їм нічого не бракувало); `check` — `200: 300; wrong values: 0`; таблиці `demo` і `outage` на місці (каталог координатора на диску).
   Якщо `status` показує `replica(s) not registered`, зачекайте ще 30 с.
   Скріншот: `images/M3-09-after-reboot.png`.

Те саме відбувається під час розгортання нової версії коду: `deploy.sh m3-v2` перезавантажує всі вузли, і дані лишаються. За бажанням це можна показати окремо.

### Перевірка 10. Нова сесія лабораторії

Наприкінці сесії Learner Lab зупиняє всі інстанси, а на початку наступної запускає їх знову; диски (і журнали реплік) зберігаються.

1. На початку наступної сесії: Start Lab → консоль → EC2 → Instances: 8 інстансів `Running` (якщо якісь `Stopped`, виділіть їх і **Start instance**).
2. Підключіться до bench-хоста заново (крок 7, усі команди підготовки) і виконайте:

   ```bash
   $K status | save new-session-status.txt
   $K check demo 300 --value v2 | save new-session-check.txt
   ```

   Очікування: як у перевірці 9. Скріншот: `images/M3-10-new-session.png`.

### Перевірка 11 (опційне завдання). Розбіжність реплік через дерева Меркла

**[Bench]**

```bash
$K divergence | save divergence-final.txt
curl -s "$C/cluster/shards/shard-a/divergence" | python3 -m json.tool | head -n 30
```

Очікування: усі фоловери `same data` за 2 запити (корені дерев збіглися, журнал не читався). Як це працює і що буде при відмінності одного ключа, показує тест `Replication.test_divergence_endpoint` (його можна показати на захисті).

---

## 9. Бенчмарк YCSB і порівняння з M2

Параметри ті самі, що в базовому прогоні M2: workload A, 100 000 записів, 200 000 операцій, 8 потоків. Три прогони, щоб бачити розкид.

1. **[Bench]** Запустіть прогін у фоні, щоб він не залежав від сесії Session Manager:

   ```bash
   nohup /opt/kvstore/current/bench/run_ycsb.sh 8 100000 200000 > /root/bench1.out 2>&1 &
   tail -f /root/bench1.out
   ```

   `tail -f` можна перервати Ctrl+C, прогін продовжиться. Кінець прогону: рядок `results: /root/ycsb-results/<час>-workloada-r100000-o200000-t8 (and s3://.../bench/...)`, перед ним таблиці `status` і `divergence`. Один прогін займає приблизно 5–10 хвилин (у M2 було 3,5).

2. **[Консоль]** Поки йде прогін: EC2 → `capstone-coordinator` → вкладка **Monitoring** → графік **CPU utilization**; те саме для `capstone-shard-a-1` і `capstone-shard-b-1`. Базовий моніторинг EC2 має крок 5 хвилин, тож графік грубий, але показує, хто навантажений більше: координатор чи лідери.
   Скріншоти: `images/M3-bench-cpu-coordinator.png`, `images/M3-bench-cpu-shard-a-1.png`, `images/M3-bench-cpu-shard-b-1.png`.
3. **[Bench]** Повторіть ще двічі (`bench2.out`, `bench3.out`), кожен раз дочекавшись кінця попереднього. Прогони мають іти строго по одному: новий прогін на старті видаляє і створює `usertable` заново, тож два паралельні прогони псують один одному дані й час. Перед кожним запуском:

   ```bash
   pgrep -af kvstore-ycsb || echo "вільно"
   ```

   Має надрукувати `вільно`. Також перевірте **CPU credit balance** координатора і лідерів (EC2 → інстанс → Monitoring). Інстанси працюють у режимі `standard`, і коли кредити закінчуються, t3.micro обмежується приблизно 10 % CPU: прогін триває в рази довше, а графік CPU стає рівною полицею. Такий прогін міряє обмеження CPU, а не реплікацію; дочекайтеся, поки баланс відновиться, і запишіть його значення в `bench/results.md`.
4. **[CloudShell]** Завантажте результати і порівняйте з M2:

   ```bash
   cd ~/m3
   BUCKET=$(aws cloudformation list-exports --query "Exports[?Name=='capstone-ArtifactBucket'].Value" --output text)
   mkdir -p out/bench-raw && aws s3 cp --quiet --recursive "s3://$BUCKET/bench/" out/bench-raw/
   RUNS=$(ls -d out/bench-raw/*-workloada-r100000-o200000-t8 | sort | tail -n 3); echo "$RUNS"
   # якщо серед прогонів є відкинуті (паралельні, без кредитів), задайте RUNS вручну: RUNS="out/bench-raw/<прогін1> out/bench-raw/<прогін2> ..."
   python3 capstone-m3/bench/compare.py capstone-m2/bench/raw/20261209T222758Z-workloada-r100000-o200000-t8 $RUNS | tee out/compare.md
   ```

   Перевірте, що `echo "$RUNS"` показав три сьогоднішні прогони M3, а не прогін M2 (у бакеті може лежати й він). Таблиця `compare.md` іде в `bench/results.md`.
   Скріншот: `images/M3-bench-compare.png`.

---

## 10. Забрати всі докази одним архівом (CloudShell → Mac)

1. **[CloudShell]**

   ```bash
   cd ~/m3
   BUCKET=$(aws cloudformation list-exports --query "Exports[?Name=='capstone-ArtifactBucket'].Value" --output text)
   mkdir -p out/evidence out/status
   aws s3 cp --quiet --recursive "s3://$BUCKET/evidence/" out/evidence/
   aws s3 cp --quiet --recursive "s3://$BUCKET/status/" out/status/
   cp ~/m3/deploy-m3-v1.txt out/
   aws cloudformation describe-stacks --stack-name capstone-app --query "Stacks[0].Outputs" --output table > out/stack-outputs.txt
   aws ec2 describe-instances --filters "Name=tag:project,Values=capstone" "Name=instance-state-name,Values=pending,running,stopping,stopped" \
     --query "sort_by(Reservations[].Instances[], &Tags[?Key=='Name']|[0].Value)[].[Tags[?Key=='Name']|[0].Value,Placement.AvailabilityZone,PrivateIpAddress,PublicIpAddress,State.Name]" \
     --output table > out/instances.txt
   tar czf m3-evidence.tar.gz out && ls -lh m3-evidence.tar.gz
   ```

2. **[CloudShell]** **Actions → Download file** → шлях `/home/cloudshell-user/m3/m3-evidence.tar.gz` → Download.
3. На Mac: двічі клацніть архів у Finder, з'явиться папка `out`. Розкладіть у репозиторії:

   | З архіву | Куди в репозиторії |
   |---|---|
   | `out/deploy-m3-v1.txt`, `out/stack-outputs.txt`, `out/instances.txt` | `capstone-m3/command_outputs/` |
   | `out/evidence/*` | `capstone-m3/command_outputs/` (назви вже збігаються з таблицею `aws_checks.md`) |
   | три теки прогонів з `out/bench-raw/` | `capstone-m3/bench/raw/` |
   | `out/compare.md` | вставити в `capstone-m3/bench/results.md`, розділ Comparison |
   | скріншоти | `capstone-m3/images/` |

4. Заповніть колонку Result у `capstone-m3/docs/m3/aws_checks.md` і незаповнені розділи в `capstone-m3/bench/results.md`.

---

## 11. Між сесіями і в кінці

- Між сесіями нічого робити не треба: лабораторія сама зупиняє інстанси. Платні поки стек існує ще й диски: 8 томів gp3 по 8 GiB, тобто 64 GiB (ціну за GB-місяць перевірте в AWS Pricing Calculator перед тим, як вносити в бюджет).
- Повністю прибрати M3 (лише коли він більше не потрібен; M4 будуватиметься на ньому): **[Консоль]** CloudFormation → `capstone-app` → **Delete**. Журнали реплік зникнуть разом з інстансами. `capstone-artifacts` і `capstone-network` залиште.

---

## 12. Пайплайн GitHub Actions (необов'язково для розгортання)

- Пуш у гілку `lab-3` і pull request запускають `m3-pipeline` → job `test`: тести на Python 3.9, `cfn-lint`, збірка YCSB-біндингу і короткий YCSB-прогін на локальному кластері з 7 процесів. Скріншот зеленого запуску: GitHub → Actions → `m3-pipeline` → запуск → Summary (`images/M3-pipeline-test.png`).
- Job `deploy` запускається лише на `main` і лише коли в secrets є облікові дані лабораторії (як у M2). `m2-pipeline` більше не розгортає нічого: обидва пайплайни писали б в один стек `capstone-app`.

---

## Якщо щось пішло не так

| Симптом | Причина | Що зробити |
|---|---|---|
| `deploy.sh`: `capstone-app is the stack of another milestone` | стек M2 не видалено | крок 4 |
| Стек `ROLLBACK_COMPLETE`, у Events `You have requested more instances ...` або `InstanceLimitExceeded` | разом з іншими інстансами більше 9 | EC2 → Instances: прибрати зайві (не з цього стека); CloudFormation → `capstone-app` → Delete; знову крок 5 |
| `deploy.sh` чекає довше 15 хвилин і друкує останні рядки журналів | вузол не стартував | S3 → бакет → `status/<вузол>.log` → Open: шукайте `refusing to start` або `Traceback`; додайте рядки до звіту |
| `waiting for: shard-a-2 (catching up with its leader ...)` довго | порожній фоловер копіює весь журнал лідера | нормально після втрати диска; час залежить від розміру журналу (`log_MB` лідера) |
| `kvctl.py status` показує `ERROR log mismatch` у нотатках фоловера | у лідера інша історія журналу (диск лідера втрачено) | у M3 відновлюється лише вручну (design.md, «Lost disks»); записати і показати як відомий ліміт |
| CloudShell: `ExpiredToken` | сесія лабораторії перезапустилась | закрити CloudShell, відкрити консоль заново з Learner Lab (`AWS`), відкрити CloudShell |
| Session Manager: Connect неактивний | агент SSM на bench-хості ще не зареєструвався | зачекати 2–3 хв, оновити сторінку |
| `kvctl.py`: `NO_ANSWER` | змінні не задані в цій сесії або координатор перезавантажується | повторити команди кроку 7; зачекати хвилину після reboot |
| `fill` у перевірці 5 повертає 503 | зупинили не той інстанс (лідера, а не фоловера) | перевірити тег `KvReplicaRole` інстансу; запустити його знову |
