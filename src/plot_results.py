#!/usr/bin/env python3
"""Build reproducible Russian-labelled plots from the final CSV outputs."""
from pathlib import Path
import json
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt

ROOT=Path(__file__).resolve().parents[1]
DATA=ROOT/'data'; OUT=ROOT/'figures'; OUT.mkdir(parents=True,exist_ok=True)
df=pd.read_csv(DATA/'results_per_lookup.csv')
ts=pd.read_csv(DATA/'timeseries_by_minute.csv')
summary=pd.read_csv(DATA/'summary_metrics.csv')
meta=json.loads((DATA/'run_metadata.json').read_text(encoding='utf-8'))
SC=[('stable','Стабильная сеть'),('churn','Динамика (churn)'),('mass_failure','Массовый уход 8% узлов')]
ALG=['Kademlia','Ping-pong']

def save(fig,name):
    fig.tight_layout()
    fig.savefig(OUT/f'{name}.png',dpi=180,bbox_inches='tight')
    fig.savefig(OUT/f'{name}.pdf',bbox_inches='tight')
    plt.close(fig)

def data(sc,alg,col):
    return df[(df.scenario==sc)&(df.algorithm==alg)&(df.success==1)][col].dropna().to_numpy()

# 01 success rate
fig,ax=plt.subplots(figsize=(9,4.8)); x=np.arange(3); w=.34
for j,a in enumerate(ALG):
    vals=[100*df[(df.scenario==s)&(df.algorithm==a)].success.mean() for s,_ in SC]
    b=ax.bar(x+(j-.5)*w,vals,w,label=a); ax.bar_label(b,fmt='%.3f%%',fontsize=8,padding=3)
ax.set_xticks(x,[l for _,l in SC]); ax.set_ylim(0,104); ax.set_ylabel('Успешные поиски, %'); ax.set_title('Доля успешных поисков по сценариям'); ax.grid(axis='y',alpha=.25); ax.legend(); save(fig,'01_success_rate')

# 02-04 logical overlay hop distributions, definition differs but disclosed
for i,(sc,label) in enumerate(SC,2):
    fig,ax=plt.subplots(figsize=(8.5,4.8))
    a=data(sc,'Kademlia','hops'); b=data(sc,'Ping-pong','hops')
    ax.boxplot([a,b],tick_labels=['Kademlia: глубина обнаружения','Ping-pong: глубина BFS'],showfliers=False)
    ax.set_ylabel('Логическая глубина, узлов'); ax.set_title(f'Распределение поисковой глубины — {label}'); ax.grid(axis='y',alpha=.25)
    save(fig,f'{i:02d}_hops_{sc}')

# 05 number of queried contacts in Kademlia
fig,ax=plt.subplots(figsize=(8.5,4.8))
for sc,label in SC:
    ax.boxplot(data(sc,'Kademlia','contacts_queried'),positions=[len(ax.lines)+1],showfliers=False)
# cleaner rewrite positions
ax.clear()
ax.boxplot([data(sc,'Kademlia','contacts_queried') for sc,_ in SC],tick_labels=[l for _,l in SC],showfliers=False)
ax.set_ylabel('Контактов, опрошенных в FIND_VALUE'); ax.set_title('Kademlia: число опрошенных контактов'); ax.grid(axis='y',alpha=.25); save(fig,'05_kademlia_contacts_queried')

# 06-08 latency
for i,(sc,label) in enumerate(SC,6):
    fig,ax=plt.subplots(figsize=(8.5,4.8))
    ax.boxplot([data(sc,a,'latency_ms') for a in ALG],tick_labels=ALG,showfliers=False)
    ax.set_ylabel('Задержка, мс'); ax.set_title(f'Распределение задержки — {label}'); ax.grid(axis='y',alpha=.25)
    save(fig,f'{i:02d}_latency_{sc}')

# 09-11 protocol messages
for i,(sc,label) in enumerate(SC,9):
    fig,ax=plt.subplots(figsize=(8.5,4.8))
    ax.boxplot([data(sc,a,'messages') for a in ALG],tick_labels=ALG,showfliers=False)
    ax.set_yscale('log'); ax.set_ylabel('Протокольных сообщений на поиск, шт. (лог. шкала)'); ax.set_title(f'Протокольный трафик — {label}'); ax.grid(axis='y',alpha=.25,which='both')
    save(fig,f'{i:02d}_messages_{sc}')

# 12-14 physical edge transmissions
for i,(sc,label) in enumerate(SC,12):
    fig,ax=plt.subplots(figsize=(8.5,4.8))
    ax.boxplot([data(sc,a,'physical_hop_transmissions') for a in ALG],tick_labels=ALG,showfliers=False)
    ax.set_ylabel('Физических передач по рёбрам, шт.'); ax.set_title(f'Передачи по физическим рёбрам — {label}'); ax.grid(axis='y',alpha=.25)
    save(fig,f'{i:02d}_physical_transmissions_{sc}')

# 15 state size + maintenance overhead
fig,axes=plt.subplots(1,2,figsize=(11,4.8))
state=[]; maint=[]; labels=[]
for sc,label in SC:
    z=summary[(summary.scenario==sc)&(summary.algorithm=='Kademlia')].iloc[0]
    state.append(z.state_size_contacts_mean); maint.append(z.maintenance_messages_per_active_node_min); labels.append(label)
axes[0].bar(labels,state); axes[0].set_ylabel('Контактов'); axes[0].set_title('Средний размер k-buckets'); axes[0].tick_params(axis='x',rotation=15); axes[0].grid(axis='y',alpha=.25)
axes[1].bar(labels,maint); axes[1].set_ylabel('Служебных сообщений / активный узел / мин'); axes[1].set_title('Фактическая стоимость обслуживания'); axes[1].tick_params(axis='x',rotation=15); axes[1].grid(axis='y',alpha=.25)
save(fig,'15_state_maintenance')

# 16 churn time series
fig,axes=plt.subplots(2,2,figsize=(11,7.2))
for a in ALG:
    z=ts[(ts.scenario=='churn')&(ts.algorithm==a)].sort_values('minute')
    axes[0,0].plot(z.minute,z.success_rate_percent,label=a)
    axes[0,1].plot(z.minute,z.latency_mean_ms,label=a)
    axes[1,0].plot(z.minute,z.messages_mean,label=a)
axes[0,0].set_title('Успешность'); axes[0,0].set_ylabel('%')
axes[0,1].set_title('Средняя задержка успешных поисков'); axes[0,1].set_ylabel('мс')
axes[1,0].set_title('Протокольные сообщения на поиск'); axes[1,0].set_ylabel('сообщений'); axes[1,0].set_yscale('log'); axes[1,0].set_yscale('log')
z=ts[(ts.scenario=='churn')&(ts.algorithm=='Kademlia')].sort_values('minute')
axes[1,1].plot(z.minute,z.routing_table_live_fraction_mean*100,label='Живые контакты в таблицах')
axes[1,1].set_title('Актуальность таблиц Kademlia'); axes[1,1].set_ylabel('% активных контактов')
for ax in axes.flat: ax.set_xlabel('Время, мин'); ax.grid(alpha=.22)
axes[0,0].legend(fontsize=8); axes[0,1].legend(fontsize=8); axes[1,0].legend(fontsize=8); save(fig,'16_timeseries_churn')

# 17 mass failure time series
fig,axes=plt.subplots(2,2,figsize=(11,7.2))
for a in ALG:
    z=ts[(ts.scenario=='mass_failure')&(ts.algorithm==a)].sort_values('minute')
    axes[0,0].plot(z.minute,z.success_rate_percent,label=a)
    axes[0,1].plot(z.minute,z.latency_mean_ms,label=a)
    axes[1,0].plot(z.minute,z.messages_mean,label=a)
z=ts[(ts.scenario=='mass_failure')&(ts.algorithm=='Kademlia')].sort_values('minute')
axes[1,1].plot(z.minute,z.routing_table_live_fraction_mean*100,label='Живые контакты в таблицах')
for ax in axes.flat: ax.axvline(30,ls='--',lw=1,label='Массовый уход 8%') if ax is not axes[1,1] else ax.axvline(30,ls='--',lw=1)
axes[0,0].set_title('Успешность'); axes[0,0].set_ylabel('%')
axes[0,1].set_title('Средняя задержка успешных поисков'); axes[0,1].set_ylabel('мс')
axes[1,0].set_title('Протокольные сообщения на поиск'); axes[1,0].set_ylabel('сообщений'); axes[1,0].set_yscale('log'); axes[1,0].set_yscale('log')
axes[1,1].set_title('Актуальность таблиц Kademlia'); axes[1,1].set_ylabel('% активных контактов')
for ax in axes.flat: ax.set_xlabel('Время, мин'); ax.grid(alpha=.22)
axes[0,0].legend(fontsize=8); axes[0,1].legend(fontsize=8); axes[1,0].legend(fontsize=8); save(fig,'17_timeseries_mass_failure')

# 18 recovery: routing table live-contact rate and service success after event
fig,ax=plt.subplots(figsize=(9,4.8))
z=ts[(ts.scenario=='mass_failure')&(ts.algorithm=='Kademlia')].sort_values('minute')
ax.plot(z.minute,z.routing_table_live_fraction_mean*100,label='Живые контакты в таблицах Kademlia')
ax.axvline(30,ls='--',label='Массовый уход (30 мин)')
ax.axhline(95,ls=':',label='Порог 95%')
ax.set_xlabel('Время, мин'); ax.set_ylabel('Доля живых контактов, %'); ax.set_title('Восстановление актуальности таблиц маршрутизации'); ax.grid(alpha=.25); ax.legend(fontsize=8); save(fig,'18_routing_recovery')

print('Figures generated:',len(list(OUT.glob('*.png'))))
