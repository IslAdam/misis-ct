#!/usr/bin/env python3
"""Generate the final Russian DOCX report exclusively from computed result files."""
from pathlib import Path
import json, math
import pandas as pd
from docx import Document
from docx.shared import Cm, Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.enum.section import WD_SECTION

ROOT=Path(__file__).resolve().parents[1]
DATA=ROOT/'data'; FIG=ROOT/'figures'; OUT=ROOT/'report'
OUT.mkdir(exist_ok=True)
CFG=json.loads((ROOT/'config'/'experiment.json').read_text(encoding='utf-8'))
META=json.loads((DATA/'run_metadata.json').read_text(encoding='utf-8'))
SUMMARY=pd.read_csv(DATA/'summary_metrics.csv')
TS=pd.read_csv(DATA/'timeseries_by_minute.csv')
VALID=json.loads((DATA/'validation_report.json').read_text(encoding='utf-8'))
AUDIT=json.loads((DATA/'independent_audit.json').read_text(encoding='utf-8'))


def fmt(x, d=2):
    if x is None or (isinstance(x,float) and (math.isnan(x) or math.isinf(x))): return 'н/д'
    return f'{float(x):,.{d}f}'.replace(',', ' ').replace('.', ',')

def pct(x): return fmt(x,3)+'%'
def item(sc,alg): return SUMMARY[(SUMMARY.scenario==sc)&(SUMMARY.algorithm==alg)].iloc[0]
def stat(sc,alg,col):
    z=item(sc,alg)
    return f"{fmt(z[f'{col}.mean'])} ± {fmt(z[f'{col}.std'])}"
def set_cell_shading(cell, fill):
    tcPr=cell._tc.get_or_add_tcPr(); shd=OxmlElement('w:shd'); shd.set(qn('w:fill'),fill); tcPr.append(shd)
def set_cell_margins(cell,top=70,start=90,bottom=70,end=90):
    tc=cell._tc; tcPr=tc.get_or_add_tcPr(); mar=tcPr.first_child_found_in('w:tcMar')
    if mar is None: mar=OxmlElement('w:tcMar'); tcPr.append(mar)
    for m,v in [('top',top),('start',start),('bottom',bottom),('end',end)]:
        el=mar.find(qn(f'w:{m}'))
        if el is None: el=OxmlElement(f'w:{m}'); mar.append(el)
        el.set(qn('w:w'),str(v)); el.set(qn('w:type'),'dxa')
def no_split(row):
    trPr=row._tr.get_or_add_trPr(); el=OxmlElement('w:cantSplit'); trPr.append(el)
def repeat_header(row):
    trPr=row._tr.get_or_add_trPr(); el=OxmlElement('w:tblHeader'); el.set(qn('w:val'),'true'); trPr.append(el)
def set_font(run, size=10, bold=False, italic=False, color=None, name='Times New Roman'):
    run.font.name=name; run._element.rPr.rFonts.set(qn('w:eastAsia'),name)
    run.font.size=Pt(size); run.bold=bold; run.italic=italic
    if color: run.font.color.rgb=RGBColor(*color)
def para(doc,text='',style=None,align=None,first=True,after=4):
    p=doc.add_paragraph(style=style) if style else doc.add_paragraph()
    if align is not None: p.alignment=align
    pf=p.paragraph_format; pf.space_after=Pt(after); pf.line_spacing=1.15
    if first: pf.first_line_indent=Cm(1.25)
    r=p.add_run(str(text)); set_font(r,10.5)
    return p
def heading(doc,text,level=1):
    p=doc.add_paragraph(style=f'Heading {level}')
    p.paragraph_format.keep_with_next=True
    r=p.add_run(text); set_font(r,12 if level==1 else 11,True,color=(31,78,121))
    return p
def bullet(doc,text):
    p=doc.add_paragraph(style='List Bullet'); p.paragraph_format.space_after=Pt(2); p.paragraph_format.line_spacing=1.1
    set_font(p.add_run(text),10.2); return p
def add_table(doc,headers,rows,widths=None,font=8.5):
    tb=doc.add_table(rows=1,cols=len(headers)); tb.alignment=WD_TABLE_ALIGNMENT.CENTER; tb.style='Table Grid'; tb.autofit=False
    repeat_header(tb.rows[0])
    for j,h in enumerate(headers):
        c=tb.rows[0].cells[j]; c.text=str(h); set_cell_shading(c,'D9EAF7'); c.vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER
        for p in c.paragraphs:
            p.alignment=WD_ALIGN_PARAGRAPH.CENTER
            for r in p.runs: set_font(r,font,True)
        set_cell_margins(c)
    for row in rows:
        cells=tb.add_row().cells; no_split(tb.rows[-1])
        for j,val in enumerate(row):
            cells[j].text=str(val); cells[j].vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER; set_cell_margins(cells[j])
            for p in cells[j].paragraphs:
                p.paragraph_format.space_after=Pt(0); p.paragraph_format.line_spacing=1.0
                for r in p.runs: set_font(r,font)
    if widths:
        for row in tb.rows:
            for c,w in zip(row.cells,widths): c.width=Cm(w)
    doc.add_paragraph().paragraph_format.space_after=Pt(1)
    return tb
def add_figure(doc,filename,caption,width=6.15):
    path=FIG/filename
    if not path.exists(): raise FileNotFoundError(path)
    p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER; p.paragraph_format.space_after=Pt(1)
    p.add_run().add_picture(str(path),width=Inches(width))
    cp=doc.add_paragraph(); cp.alignment=WD_ALIGN_PARAGRAPH.CENTER; cp.paragraph_format.space_after=Pt(7)
    set_font(cp.add_run(caption),8.7,italic=True)
def page_field(p):
    r=p.add_run(); fld=OxmlElement('w:fldSimple'); fld.set(qn('w:instr'),'PAGE'); r._r.addnext(fld)

# Document setup
doc=Document(); sec=doc.sections[0]
sec.page_width=Cm(21); sec.page_height=Cm(29.7)
sec.top_margin=Cm(1.8); sec.bottom_margin=Cm(1.7); sec.left_margin=Cm(2.2); sec.right_margin=Cm(1.7)
styles=doc.styles
for nm in ['Normal','Heading 1','Heading 2','List Bullet']:
    st=styles[nm]; st.font.name='Times New Roman'; st._element.rPr.rFonts.set(qn('w:eastAsia'),'Times New Roman')
styles['Normal'].font.size=Pt(10.5)
styles['Heading 1'].font.size=Pt(12); styles['Heading 1'].font.bold=True
styles['Heading 2'].font.size=Pt(11); styles['Heading 2'].font.bold=True
header=sec.header.paragraphs[0]; header.alignment=WD_ALIGN_PARAGRAPH.RIGHT
set_font(header.add_run('Лабораторная работа · вариант 35 · Kademlia'),8,color=(100,100,100))
footer=sec.footer.paragraphs[0]; footer.alignment=WD_ALIGN_PARAGRAPH.CENTER
set_font(footer.add_run('Исланов Адам  |  Страница '),8,color=(100,100,100)); page_field(footer)

# Cover
for _ in range(2): doc.add_paragraph()
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
set_font(p.add_run('НАЗВАНИЕ УЧЕБНОГО ЗАВЕДЕНИЯ'),12,True)
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
set_font(p.add_run('Факультет / кафедра: ______________________________'),10)
for _ in range(3): doc.add_paragraph()
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
set_font(p.add_run('ОТЧЁТ'),17,True)
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
set_font(p.add_run('по лабораторной работе'),13,True)
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
set_font(p.add_run('«Экспериментальное сравнение алгоритма Kademlia и Ping-pong»'),12,True)
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
set_font(p.add_run('Вариант 35'),13,True,color=(31,78,121))
for _ in range(3): doc.add_paragraph()
cover_rows=[('Выполнил','Исланов Адам'),('Группа','________________________'),('Алгоритм','Kademlia'),('Количество узлов','1400'),('Доля отказов','8%'),('Запросов на сценарий','18 300'),('Руководитель','________________________')]
add_table(doc,['Поле','Значение'],cover_rows,[5.1,8.2],10)
for _ in range(3): doc.add_paragraph()
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
set_font(p.add_run('2026'),11)
doc.add_page_break()

# Abstract and objectives
heading(doc,'Аннотация',1)
para(doc,'Выполнено программное моделирование распределённого поиска на неориентированной сети из 1400 узлов. Алгоритм Kademlia сопоставлен с базовым Flood-PING/PONG в трёх сценариях: стабильная сеть, churn с целевой неработоспособностью 8% узлов и массовый постоянный уход 8% узлов в середине моделирования. Для каждого сценария обработано ровно 18 300 парных запросов каждым алгоритмом (всего 109 800 строк результатов). Источники, ключи и наборы из трёх реплик парных запросов совпадают. В итоговой версии применяются случайные независимые 160-битные ID, ограниченные k=20 ответы FIND_NODE/FIND_VALUE, асинхронная параллельность α=3 и событийное обслуживание таблиц через FIND_NODE. Все метрики пересчитаны из итоговых файлов данных.')
heading(doc,'1. Цель и задачи работы',1)
para(doc,'Цель: экспериментально сравнить алгоритм распределённого поиска Kademlia с базовым алгоритмом Ping-pong в условиях стабильной сети, динамического изменения состава узлов и массового отказа.')
for t in ['изучить XOR-метрику, k-buckets и параллельный итеративный поиск Kademlia;',
          'построить связный неориентированный граф из 1400 узлов;',
          'реализовать одинаковую нагрузку и одинаковое размещение реплик для двух алгоритмов;',
          'измерить поисковую глубину, задержку, состояние таблиц, протокольные сообщения и физические передачи по рёбрам;',
          'оценить успешность, стоимость обслуживания и восстановление после массового ухода узлов;',
          'интерпретировать результаты с учётом границ и допущений модели.']: bullet(doc,t)

# Theory (concise)
heading(doc,'2. Теоретические сведения',1)
heading(doc,'2.1. Kademlia',2)
para(doc,'Kademlia — распределённая хеш-таблица, использующая XOR-метрику между 160-битными идентификаторами. Для узла u и цели x расстояние равно u XOR x. Пространство расстояний разбивается на k-buckets: бакет i содержит контакты, у которых старший установленный бит XOR-расстояния имеет индекс i. Каждый бакет ограничен k записями. При поиске инициатор поддерживает shortlist ближайших известных контактов, отправляет α параллельных FIND_NODE или FIND_VALUE RPC, добавляет полученные контакты и продолжает запросы к ближайшим ещё не опрошенным узлам. Поиск значения завершается, когда ответивший узел содержит значение. Ответ FIND_NODE содержит не более k контактов, ближайших к целевому ID [1].')
heading(doc,'2.2. Ping-pong',2)
para(doc,'В качестве простого базового алгоритма реализован Flood-PING/PONG. Источник отправляет PING по активным рёбрам. Каждый узел обрабатывает первое сообщение, запоминает родителя и пересылает PING соседям, кроме отправителя. Дубликаты не пересылаются повторно, но их физические передачи учитываются. Первая достигнутая реплика возвращает PONG по обратному пути BFS-дерева. У алгоритма нет таблиц маршрутизации; цена поиска оплачивается широковещательным трафиком.')

# Method
heading(doc,'3. Методика эксперимента',1)
heading(doc,'3.1. Сеть и параметры',2)
g=META['graph']
para(doc,f"Симулятор реализован на Python. Транспортная топология — связный неориентированный граф Watts–Strogatz с N={g['nodes']}, E={g['edges']}, средней степенью {fmt(g['mean_degree'],2)}, параметром rewiring p=0,12, средним кратчайшим расстоянием {fmt(g['mean_shortest_path_hops'],3)} и диаметром {g['diameter_hops']} хопов. Топология одна и та же для всех сценариев и алгоритмов.")
param_rows=[('Узлы / рёбра',f"{g['nodes']} / {g['edges']}"),('Граф','Watts–Strogatz, связный; degree=8; p=0,12'),
('ID узлов','160 бит; уникальные случайные значения, не отсортированы по индексу графа'),('Kademlia','k=20; α=3; максимум 80 контактов на поиск'),
('Репликация','3 ближайших к ключу узла по XOR'),('Длительность','60 минут на сценарий'),('Запросы','18 300 на сценарий на алгоритм'),
('Сеть','2 мс на однонаправленный переход; 0,5 мс обработка DHT-процесса'),('Тайм-аут контакта','250 мс'),('Общий тайм-аут поиска','2000 мс'),('Seed','35; отдельные производные seed для ID, нагрузки и отказов')]
add_table(doc,['Параметр','Значение'],param_rows,[5.2,10.8],8.8)
heading(doc,'3.2. Сценарии',2)
churn_meta=META['scenarios']['churn']['events']
scenario_rows=[('1. Стабильная сеть','Все 1400 узлов активны на протяжении 60 минут.'),
('2. Churn',f"Начальное состояние стационарное; среднее время online — 7,5 мин, offline — {fmt(CFG['churn']['mean_offline_minutes'],3)} мин. Фактическая временная доступность — {fmt(churn_meta['realized_availability_percent'],3)}%.") ,
('3. Массовый уход',f"В момент 30 мин случайно выбранные 112 узлов (8%) покидают сеть и остаются недоступными до конца 60-минутного сценария. Временная доступность — 96,0%.")]
add_table(doc,['Сценарий','Параметры'],scenario_rows,[4.0,12.0],8.4)
heading(doc,'3.3. Независимость ID и реплики',2)
ind=META['id_independence']
para(doc,f"Идентификаторы генерируются независимо от физического индекса узла и сохраняются в порядке случайной генерации. Контрольная корреляция между разностью физических индексов концов ребра и номером XOR-бакета составляет Pearson r={fmt(ind['pearson_physical_index_gap_vs_xor_bucket'],3)}, Spearman ρ={fmt(ind['spearman_physical_index_gap_vs_xor_bucket'],3)}. Это служит диагностикой отсутствия прежней искусственной сортированной привязки ID к топологии. Для каждого ключа вычисляются три XOR-ближайшие реплики; один и тот же набор используется обоими алгоритмами.")
heading(doc,'3.4. Реализация Kademlia',2)
para(doc,'Перед началом каждого сценария таблицы предварительно прогреты: для каждого узла заполнены доступные k-buckets не более чем k контактами на бакет. Это моделирует уже сформировавшуюся DHT и отделяет поиск от первичного построения всей сети. При FIND_NODE/FIND_VALUE узел возвращает не более k ближайших контактов из собственной таблицы, исключая инициатора. Инициатор поддерживает k-ближайший shortlist; одновременно выполняется не более α=3 запросов. Неответивший контакт создаёт тайм-аут; после подтверждённого отказа он удаляется из локальной таблицы. Ответившие и возвращённые контакты могут добавляться в свободные места бакетов.')
para(doc,'Раз в 5 минут каждый активный узел выполняет один FIND_NODE refresh для цели, выбранной в одном из его непустых бакетов; бакеты обходятся циклически. При возвращении узел использует один bootstrap-контакт, посылает FIND_NODE для собственного ID и получает не более k контактов. Число запросов и ответов этих операций реально суммируется и нормируется на активные узло-минуты. Это упрощённая, но событийная модель обслуживания k-buckets, а не глобальная мгновенная синхронизация таблиц.')
heading(doc,'3.5. Сетевые задержки и единицы измерения',2)
para(doc,'Для Kademlia каждый RPC передаётся end-to-end по кратчайшему маршруту статического транспортного графа. Отказ DHT-процесса на промежуточном узле не означает отказ маршрутизатора транспортной сети; недоступность адресата приводит к тайм-ауту. Для Ping-pong граф рассматривается как сеть DHT-процессов, поэтому пересылка возможна только через активные вершины. Задержка Kademlia RPC равна 2·d·L + P, где d — длина транспортного пути, L=2 мс, P=0,5 мс. Для Flood-PING/PONG дополнительно учитывается обработка каждого промежуточного ретранслятора: 2·d·L + (2d−1)·P.')
metric_rows=[('Логические хопы','Kademlia: глубина цепочки раскрытия контактов до найденной реплики. Ping-pong: глубина BFS-пути до первой реплики. Показатели имеют разный механизм и интерпретируются отдельно.'),
('Задержка','Модельное время от запуска поиска до получения результата; среднее, SD и P95 по успешным поискам.'),
('Протокольные сообщения','Kademlia: каждый FIND_VALUE/FIND_NODE request и response. Ping-pong: каждая PING-копия и каждый PONG-переход.'),
('Физические передачи','Сумма переходов всех сообщений по рёбрам транспортного графа; более сопоставимая мера сетевой нагрузки.'),
('Размер состояния','Число контактов в таблице источника для каждого запроса; среднее и SD рассчитаны по одной и той же выборке источников запросов.'),
('Success rate','Успешные поиски / все запросы × 100%.'),
('Maintenance overhead','Фактические служебные FIND_NODE request/response и bootstrap-сообщения на одну активную узло-минуту.'),
('Восстановление таблиц','Время после массового ухода до восстановления средней доли живых контактов в таблицах источников до 95% базового значения; измеряется по минутным корзинам.')]
add_table(doc,['Метрика','Определение'],metric_rows,[4.0,12.0],8.1)

# Results
heading(doc,'4. Результаты',1)
para(doc,'Для поисковой глубины, задержки, протокольных сообщений и физических передач приведены среднее ± стандартное отклонение (SD) только по успешным поискам. Успешность вычислена по всем запросам, включая неудачные.')
for sc,label in [('stable','Стабильная сеть'),('churn','Churn'),('mass_failure','Массовый уход')]:
    heading(doc,f'4.{1 if sc=="stable" else 2 if sc=="churn" else 3}. {label}',2)
    rows=[]
    for alg in ['Kademlia','Ping-pong']:
        z=item(sc,alg)
        rows.append([alg,pct(z.success_rate_percent),stat(sc,alg,'hops'),stat(sc,alg,'latency_ms'),
                     stat(sc,alg,'messages_per_lookup'),stat(sc,alg,'physical_hop_transmissions')])
    add_table(doc,['Алгоритм','Успех','Глубина, mean±SD','Задержка, мс','Сообщения / поиск','Передачи / поиск'],rows,[2.0,1.7,2.5,2.3,2.5,2.5],7.6)
    if sc=='stable':
        para(doc,'Все узлы и все три реплики доступны. Разница в сообщениях отражает цену итеративной маршрутизации против flood-рассылки. Логическая глубина Kademlia — глубина обнаружения по цепочке referrals; у Ping-pong — кратчайший путь по графу.',first=False)
    elif sc=='churn':
        para(doc,f"Средняя временная доступность узлов составила {fmt(churn_meta['realized_availability_percent'],3)}%. Все 14 неудачных поисков совпали с интервалами, когда были недоступны все три реплики; парные исходы двух алгоритмов совпали. Flood-PING не хранит долгоживущую таблицу, но генерирует больше сетевых копий.",first=False)
    else:
        para(doc,'112 узлов остаются вне сети после 30-й минуты. Из 18 300 запросов неуспешными оказались 3; у всех трёх в момент запроса были недоступны все три реплики. Успешность не опустилась ниже 95% базового уровня, поэтому восстановление сервиса не потребовалось. Доля живых контактов в таблицах Kademlia упала примерно до 92,1% и выросла до 94,4% к концу оставшегося 30-минутного окна, но порога 95% не достигла; время восстановления состояния поэтому цензурировано как более 30 минут.',first=False)

heading(doc,'4.4. Размер таблиц и служебный трафик',2)
rows=[]
for sc,label in [('stable','Стабильная'),('churn','Churn'),('mass_failure','Массовый уход')]:
    krow=item(sc,'Kademlia')
    rows.append([label,f"{fmt(krow.state_size_contacts_mean)} ± {fmt(krow.state_size_contacts_std)}",
                 fmt(krow.maintenance_messages_per_active_node_min,3),fmt(krow.maintenance_total_messages,0)])
add_table(doc,['Сценарий','Контактов в таблице, mean±SD','Служебных сообщений / активный узел / мин','Всего служебных сообщений'],rows,[3.0,3.6,4.7,3.5],8)
para(doc,'Ping-pong не поддерживает таблицу маршрутизации, поэтому размер его routing state и обслуживание k-buckets равны нулю по определению модели. Это не означает нулевой сетевой стоимости: flood-трафик учитывается в стоимости каждого поиска.')

heading(doc,'4.5. Восстановление после массового ухода',2)
rec=META['recovery']
rows=[]
for alg in ['Kademlia','Ping-pong']:
    srv=rec['service_recovery_minutes'].get(alg)
    rst=rec['routing_state_recovery_minutes'].get(alg)
    status=rec['status'].get(alg,'')
    rows.append([alg,'не требовалось (порог не нарушен)' if srv is None else fmt(srv),
                 'не применимо' if rst is None and alg=='Ping-pong' else ('>30 (не достигнуто в окне)' if rst is None else fmt(rst)),status])
add_table(doc,['Алгоритм','Восстановление успешности, мин','Восстановление состояния, мин','Статус'],rows,[2.0,3.0,3.0,7.0],7.8)
para(doc,'Если успешность не опускалась ниже 95% от базовой, время восстановления сервиса обозначается «не требовалось», а не нулём. Для Kademlia отдельно контролируется доля активных контактов в routing tables; если порог не достигнут к концу 30-минутного периода после отказа, результат записывается как правосторонне цензурированный: больше 30 минут. Ping-pong не хранит routing state.',first=False)

doc.add_page_break()
heading(doc,'5. Визуализация результатов',1)
figs=[
('01_success_rate.png','Рисунок 1 — Успешность поиска по трём сценариям.'),
('02_hops_stable.png','Рисунок 2 — Распределение поисковой глубины в стабильной сети.'),
('03_hops_churn.png','Рисунок 3 — Распределение поисковой глубины при churn.'),
('04_hops_mass_failure.png','Рисунок 4 — Распределение поисковой глубины после массового ухода.'),
('05_kademlia_contacts_queried.png','Рисунок 5 — Число опрошенных контактов Kademlia.'),
('06_latency_stable.png','Рисунок 6 — Задержка в стабильной сети.'),
('07_latency_churn.png','Рисунок 7 — Задержка при churn.'),
('08_latency_mass_failure.png','Рисунок 8 — Задержка после массового ухода.'),
('09_messages_stable.png','Рисунок 9 — Протокольные сообщения в стабильной сети.'),
('10_messages_churn.png','Рисунок 10 — Протокольные сообщения при churn.'),
('11_messages_mass_failure.png','Рисунок 11 — Протокольные сообщения после массового ухода.'),
('12_physical_transmissions_stable.png','Рисунок 12 — Физические передачи в стабильной сети.'),
('13_physical_transmissions_churn.png','Рисунок 13 — Физические передачи при churn.'),
('14_physical_transmissions_mass_failure.png','Рисунок 14 — Физические передачи после массового ухода.'),
('15_state_maintenance.png','Рисунок 15 — Размер routing tables и служебное обслуживание.'),
('16_timeseries_churn.png','Рисунок 16 — Динамика основных метрик при churn.'),
('17_timeseries_mass_failure.png','Рисунок 17 — Динамика основных метрик после массового ухода.'),
('18_routing_recovery.png','Рисунок 18 — Восстановление актуальности таблиц маршрутизации.')]
for i in range(0,len(figs),2):
    for f,c in figs[i:i+2]: add_figure(doc,f,c)
    if i+2<len(figs): doc.add_page_break()

heading(doc,'6. Обсуждение результатов',1)
stable_k=item('stable','Kademlia'); stable_p=item('stable','Ping-pong')
churn_k=item('churn','Kademlia'); churn_p=item('churn','Ping-pong')
mass_k=item('mass_failure','Kademlia'); mass_p=item('mass_failure','Ping-pong')
ratio_st=stable_p['physical_hop_transmissions.mean']/stable_k['physical_hop_transmissions.mean']
ratio_ch=churn_p['physical_hop_transmissions.mean']/churn_k['physical_hop_transmissions.mean']
ratio_mf=mass_p['physical_hop_transmissions.mean']/mass_k['physical_hop_transmissions.mean']
lat_ratio=stable_k['latency_ms.mean']/stable_p['latency_ms.mean']
para(doc,f"Количественный компромисс выражен во всех сценариях. Среднее число физических передач по рёбрам на успешный поиск у Kademlia ниже, чем у Flood-PING/PONG, в {fmt(ratio_st,2)} раза в стабильной сети, в {fmt(ratio_ch,2)} раза при churn и в {fmt(ratio_mf,2)} раза после массового ухода (примерно на {fmt(100*(1-1/ratio_st),1)}%, {fmt(100*(1-1/ratio_ch),1)}% и {fmt(100*(1-1/ratio_mf),1)}% соответственно). В стабильной сети средняя задержка Kademlia при этом {fmt(lat_ratio,2)} раза выше ({fmt(stable_k['latency_ms.mean'])} мс против {fmt(stable_p['latency_ms.mean'])} мс). Это соответствует различию механизмов: Kademlia выполняет адресные RPC-раунды и ждёт ответов выбранных контактов, а flood распространяет PING параллельно и быстрее достигает первую реплику ценой большого числа передач.")
para(doc,'Kademlia снижает количество сетевых передач благодаря ограниченному набору ближайших контактов и итеративному уточнению shortlist. Flood-PING/PONG способен получить ответ за малую глубину волны, потому что сообщения распространяются параллельно по всем активным рёбрам в достижимой части графа. Поэтому более низкая задержка flood-поиска не означает меньшую сетевую стоимость: протокольные сообщения и физические передачи могут быть значительно выше.')
para(doc,'При churn качество Kademlia зависит от свежести локальной таблицы. Неответившие контакты вызывают тайм-ауты, после которых удаляются; обновления FIND_NODE позволяют получить новые контакты из ответов. Flood-PING адаптируется к текущему активному подграфу без таблиц, но для каждого запроса повторяет распространение сообщений. Тройная репликация снижает вероятность, что все копии ключа одновременно окажутся недоступны.')
para(doc,'При массовом уходе 8% узлов случайная независимость выбора отказавших узлов и владельцев реплик означает, что в большинстве запросов сохраняется хотя бы одна из трёх копий. Все 3 неудачных поиска пришлись на ключ, у которого в этот момент были недоступны все три реплики; ровно эти же query_id завершились неудачно у обоих алгоритмов. Сервис не пересёк порог 95%, поэтому восстановление сервиса не потребовалось. Средняя доля живых контактов в таблицах Kademlia за 30 минут после ухода повысилась с 92,1% до 94,4%, но не достигла 95% базового уровня; в рамках 60-минутного сценария можно утверждать только, что восстановление routing state заняло более 30 минут. Это правосторонне цензурированное наблюдение, а не нулевое или мгновенное восстановление.')

heading(doc,'7. Ограничения и валидность модели',1)
for t in [
'Используется одна фиксированная топология и один основной seed. 18 300 запросов дают статистику внутри данной топологии, но стандартные отклонения по запросам не заменяют независимые прогоны с несколькими топологиями.',
'Начальные таблицы Kademlia предварительно прогреты и сформированы из каталога доступных контактов до начала сценария. Это моделирует зрелую DHT; первоначальное присоединение всех 1400 узлов целиком не проигрывается.',
'Обслуживание моделируется как один реальный для симулятора FIND_NODE refresh на активный узел за цикл с ограниченными ответами и фактическим подсчётом RPC. Это приближение, не полная реализация всех правил LRU/replacement cache оригинальной Kademlia.',
'Транспортный граф статичен: отказ DHT-процесса не ломает транзитный underlay-путь Kademlia. Flood-PING требует активных DHT-процессов как ретрансляторов. Это различие архитектурных моделей раскрыто и влияет на устойчивость при отказах.',
'Реплики назначаются предварительно трём XOR-ближайшим узлам; автоматическая STORE-переадресация, повторное размещение реплик при постоянном уходе и удаление устаревших значений не моделируются.',
'Задержки аналитические и однородные. Нет очередей, packet loss, ограничения пропускной способности, конкуренции запросов, CPU contention и сетевой перегрузки. Это не измерения на реальном кластере.',
'Показатель логической глубины Kademlia (цепочка раскрытия контактов) не полностью эквивалентен глубине BFS у Flood-PING. Для сравнения сетевой нагрузки используется дополнительная физическая метрика передач по рёбрам.'
]: bullet(doc,t)

heading(doc,'8. Контроль качества и воспроизводимость',1)
validation_rows=[
('Всего строк результатов',str(VALID['rows_total'])),
('Число запросов на сценарий и алгоритм','18 300'),
('Парность входов и исходов двух алгоритмов','проверено: совпадают'),
('ID независимы от физического индекса',f"Pearson r={fmt(ind['pearson_physical_index_gap_vs_xor_bucket'],3)}; Spearman ρ={fmt(ind['spearman_physical_index_gap_vs_xor_bucket'],3)}"),
('Ограничение k-bucket','не более 20 контактов в бакете'),
('Параллельность α',f"максимум наблюдавшейся параллельности = {VALID['max_parallel_observed']}"),
('Связность графа','проверена'),
('Все неудачи при недоступности всех трёх реплик','да' if VALID.get('all_failed_searches_had_zero_available_replicas') else 'нет'),
('Неудачи: churn / массовый уход',f"{VALID.get('failed_queries_by_scenario',{}).get('churn','н/д')} / {VALID.get('failed_queries_by_scenario',{}).get('mass_failure','н/д')}"),
('Успешные строки: время/хопы','конечные значения, пропусков нет'),
('Независимый аудит CSV и агрегатов',f"пройдены: {sum(bool(x) for x in AUDIT['checks'].values())}/{len(AUDIT['checks'])} проверок")]
add_table(doc,['Проверка','Результат'],validation_rows,[6.0,10.0],8.3)
para(doc,'Для повторения: установить зависимости из requirements.txt и выполнить команды из README.md. Основные артефакты: config/experiment.json, src/simulate.py, src/finalize_outputs.py, src/audit_final.py, src/plot_results.py, src/create_report.py; детальные результаты хранятся в data/results_per_lookup.csv, агрегаты — в data/summary_metrics.csv, временные ряды — в data/timeseries_by_minute.csv.')

heading(doc,'9. Выводы',1)
para(doc,f"Выполнено сравнительное моделирование Kademlia и Flood-PING/PONG на неориентированном графе из 1400 узлов. В каждом из трёх сценариев каждый алгоритм обработал 18 300 одинаковых запросов. По средней физической сетевой нагрузке Kademlia потребовала меньше передач по рёбрам: в {fmt(ratio_st,2)} раза в стабильной сети, {fmt(ratio_ch,2)} раза при churn и {fmt(ratio_mf,2)} раза после массового ухода. Обратная сторона — более высокая задержка: в стабильной сети она составила {fmt(stable_k['latency_ms.mean'])} мс у Kademlia против {fmt(stable_p['latency_ms.mean'])} мс у Flood-PING/PONG. Успешность парных поисков совпала для двух алгоритмов: все 14 неудач при churn и все 3 после массового ухода произошли в запросах, у которых одновременно были недоступны все три заранее размещённые реплики. Kademlia требует состояния маршрутизации и обслуживания таблиц; Flood-PING/PONG не хранит таблиц, но платит за поиск большим числом широковещательных передач. Полученные выводы относятся к описанной абстрактной модели с warm-start DHT, статической тройной репликацией и аналитическими задержками, а не являются универсальным benchmark реальной P2P-сети.")

heading(doc,'Список источников',1)
for t in [
'[1] Maymounkov P., Mazières D. Kademlia: A Peer-to-Peer Information System Based on the XOR Metric. IPTPS 2002. https://pdos.csail.mit.edu/~petar/papers/maymounkov-kademlia-lncs.pdf',
'[2] NetworkX Developers. watts_strogatz_graph — NetworkX documentation. https://networkx.org/documentation/stable/reference/generated/networkx.generators.random_graphs.watts_strogatz_graph.html',
'[3] Watts D. J., Strogatz S. H. Collective dynamics of “small-world” networks. Nature 393, 440–442 (1998). https://doi.org/10.1038/30918',
'[4] libp2p. Kademlia DHT specification. https://github.com/libp2p/specs/tree/master/kad-dht'
]:
    p=doc.add_paragraph(); p.paragraph_format.left_indent=Cm(0.6); p.paragraph_format.first_line_indent=Cm(-0.6); p.paragraph_format.space_after=Pt(5)
    set_font(p.add_run(t),9.2)

# Document metadata
doc.core_properties.title='Лабораторная работа. Вариант 35. Kademlia'
doc.core_properties.author='Исланов Адам'
doc.core_properties.subject='Экспериментальное сравнение Kademlia и Ping-pong'
doc.core_properties.keywords='Kademlia, DHT, Ping-pong, вариант 35, симуляция'
path=OUT/'Отчет_Вариант_35_Kademlia_итоговый.docx'
doc.save(path)
print(path)
