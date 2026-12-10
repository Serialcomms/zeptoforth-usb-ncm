import sys,re
def tokens(text):
    out=[];i=0;n=len(text);line=1
    while i<n:
        c=text[i]
        if c=='\n': line+=1;i+=1;continue
        if c.isspace(): i+=1;continue
        j=i
        while j<n and not text[j].isspace(): j+=1
        t=text[i:j]
        if t=='\\':
            while j<n and text[j]!='\n': j+=1
            i=j;continue
        if t=='(':
            k=text.find(')',j)
            if k<0:k=n
            line+=text.count('\n',i,k);i=k+1;continue
        if t in ('."','s"','c"','.(','abort"','s\\"','.\\"'):
            end=')' if t=='.(' else '"'
            k=text.find(end,j+1)
            if k<0:k=n
            line+=text.count('\n',i,k);i=k+1;continue
        if t in ('[char]','char',"[']","'",'postpone','\\\\'):
            k=j
            while k<n and text[k].isspace(): k+=1
            m=k
            while m<n and not text[m].isspace(): m+=1
            out.append((t+' '+text[k:m],line));i=m;continue
        out.append((t,line));i=j
    return out
OPEN={'if':'then','begin':'LOOP','do':'DO','?do':'DO','case':'endcase','of':'endof','ofstr':'endof','ofstrcase':'endof','[:':';]','{':'}','[if]':'[then]','[':']'}
def check(path):
    errs=[]
    st=[];indef=None
    for t,l in tokens(open(path,errors='replace').read()):
        tl=t.lower()
        if tl in (':',':noname') and not st and indef is None: indef=l;continue
        if tl=='{':
            st.append(('}',l));continue
        if st and st[-1][0]=='}':
            if tl=='}': st.pop()
            continue
        if tl in OPEN and tl not in('{',):
            st.append((OPEN[tl],l));continue
        if tl in('else','[else]'):
            want='then' if tl=='else' else '[then]'
            if not st or st[-1][0]!=want: errs.append((l,t,'no open if'))
            continue
        if tl=='while':
            if not any(x[0]=='LOOP' for x in st): errs.append((l,t,'no begin'))
            continue
        close=None
        if tl in('then','endcase','endof',';]','[then]',']'): close=tl
        elif tl in('until','again','repeat'): close='LOOP'
        elif tl in('loop','+loop'): close='DO'
        if close:
            if not st or st[-1][0]!=close: errs.append((l,t,'expected %s'%(st[-1][0] if st else 'nothing')))
            else: st.pop()
            continue
        if tl==';' and indef is not None:
            rem=[x for x in st if x[0] not in('[then]',)]
            if rem: errs.append((l,';','unclosed %s from line %d'%(rem[-1][0],rem[-1][1])))
            st=[x for x in st if x[0]=='[then]'];indef=None
    return errs
for p in sys.argv[1:]:
    e=check(p)
    print(p,len(e))
    for x in e[:6]: print('   ',x)
