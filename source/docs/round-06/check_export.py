"""只读校验学院开题/毕业总表、签到、教师分组和快查。openpyxl 3.1+。"""
from pathlib import Path
from collections import Counter
import json, argparse, re
from openpyxl import load_workbook
T=json.loads(Path(__file__).with_name('layouts.json').read_text(encoding='utf8'))['templates']
def need(ok, msg):
    if not ok: raise ValueError(msg)
def txt(x): return '' if x is None else str(x).strip()
def read(path, key, sheet=None):
    b=load_workbook(path, data_only=False, keep_links=False)
    try:
        s=b[sheet] if sheet else b.worksheets[0]
        need(s.sheet_state=='visible',key+' 工作表不可见')
        rows=[]
        for i,cells in enumerate(s.rows,1):
            need(not any(c.data_type in ('e','f') for c in cells),f'{key} 行{i}含错误或公式，需人工核实')
            rows.append([txt(c.value) for c in cells])
        return rows
    finally:b.close()
def block(path,key,sheet=None):
    h=T[key]['headers']; rows=read(path,key,sheet)
    n=h.index('学号'); heads=[i for i,r in enumerate(rows) if r[:len(h)]==h]
    need(heads and heads[0]==1,key+' 表头或列序不符')
    panels={}; students={}
    for j,i in enumerate(heads):
        start=rows[i+1]; lines=start[2].splitlines()
        need(len(lines)==2,f'{key} 第{j+1}组教室格式错误')
        group,room=map(txt,lines)
        teachers=tuple(map(txt,start[1].splitlines()))
        need(group and room and group not in panels and len(teachers)==3 and all(teachers),f'{key} 第{j+1}组信息异常')
        count=0
        for k in range(i+1,heads[j+1]-1 if j+1<len(heads) else len(rows)):
            r=rows[k]; sid=r[n]
            if not sid:
                need(not any(r[4:len(h)]),f'{key} 行{k+1}有明细无学号')
                continue
            need(sid not in students and r[n-1] and r[0].isdigit(),f'{key} 行{k+1}学号重复或信息不完整')
            count+=1
            students[sid]=(r[n-1],r[n+1],group,room)
        panels[group]=(teachers,room,start[3],count)
    return students,panels
def flat(path,key,sheet=None):
    h=T[key]['headers']; rows=read(path,key,sheet)
    need(rows and rows[0]==h,key+' 表头或列数错误')
    out={}
    for i,r in enumerate(rows[1:],2):
        if not any(r):continue
        sid=r[h.index('学号')]
        need(sid and sid not in out,f'{key} 行{i}学号为空或重复')
        out[sid]=dict(zip(h,r))
    return out
def verify(full,kind,sheet=None,sign=None,sign_sheet=None,student=None,teacher=None):
    stu,panels=block(full,kind,sheet)
    issues=[]
    if sign:
        other,info=block(sign,'defense_sign' if kind=='defense_full' else 'proposal_sign',sign_sheet)
        if stu!=other:issues.append('签到与总表学生记录不一致')
        for i,g in enumerate(panels,1):
            if panels[g]!=info.get(g):issues.append(f'第{i}个组块评委、教室、秘书或人数不一致')
        if panels.keys()!=info.keys():issues.append('组别集合不同')
    if student:
        q=flat(student,'student6')
        view={k:tuple(v[t] for t in ('姓名','专业班级','答辩组别','答辩教室')) for k,v in q.items()}
        if stu!=view:issues.append('学生快查与总表名单或分配不一致')
    if teacher:
        r=read(teacher,'teacher7'); need(r[0]==T['teacher7']['headers'],'教师快查表头不符')
        expected=Counter((g,t,'答辩组长' if j==0 else '答辩组成员',room,f'{count}人') for g,(ts,room,_,count) in panels.items() for j,t in enumerate(ts))
        actual=Counter((v[1],v[0],v[2],v[3],v[6]) for v in r[1:] if any(v) and v[2]!='预备答辩教师')
        if actual!=expected:issues.append('教师快查角色、人员、教室或人数不一致')
    return dict(students=len(stu),groups=len(panels),issues=issues)
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('full')
    p.add_argument('--kind',choices=['proposal_full','proposal_second','defense_full'],default='proposal_full')
    for k in ('sheet','sign','sign-sheet','student','teacher'):p.add_argument('--'+k)
    try: result=verify(**vars(p.parse_args()))
    except (KeyError,ValueError,IndexError,OSError) as e: raise SystemExit('未能校验，请检查文件和表结构。'+(str(e) if isinstance(e,ValueError) else ''))
    print(json.dumps(result,ensure_ascii=False));raise SystemExit(int(bool(result['issues'])))
