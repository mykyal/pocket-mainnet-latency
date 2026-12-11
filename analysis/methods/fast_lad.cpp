// Numerical exact affine L1 subset enumeration with convex screening.
#include <algorithm>
#include <cmath>
#include <limits>
#include <vector>
#include <array>
#include <utility>
struct Fit {double loss=INFINITY,a=0,b=0;};
struct Eval{double loss,b,g;};
Eval evaluate(const double*t,const double*d,int n,double a,double bmin,bool fixedzero){
 std::pair<double,int> z[64]; for(int i=0;i<n;i++)z[i]={t[i]-a*d[i],i};
 double b=bmin,g=0,loss=0;
 if(!fixedzero){std::sort(z,z+n); b=std::max(bmin,(z[(n-1)/2].first+z[n/2].first)*.5);}
 if(!fixedzero && b>bmin){
   for(int i=0;i<n;i++){double sign=i<n/2?-1:(i>=(n+1)/2?1:0);g-=sign*d[z[i].second]; loss+=std::abs(z[i].first-b);}
 }else{
   int signsum=0;int ties[64],nt=0;
   for(int i=0;i<n;i++){double v=t[i]-a*d[i]-b;int s=v>0?1:(v<0?-1:0);g-=s*d[i];signsum+=s;loss+=std::abs(v);if(!s)ties[nt++]=i;}
   if(!fixedzero)for(int j=0;j<nt&&signsum>0;j++,signsum--)g+=d[ties[j]];
 }
 return {loss,b,g};
}
// Weighted profile: b is the lower weighted median clipped to bmin. g is a valid subgradient of the
// profiled loss in alpha: residuals tied with b take a common sign so the intercept condition holds.
Eval evaluate_w(const double*t,const double*d,const double*w,int n,double a,double bmin,bool fixedzero){
 std::pair<double,int> z[64]; double total=0; for(int i=0;i<n;i++){z[i]={t[i]-a*d[i],i};total+=w[i];}
 double b=bmin;
 if(!fixedzero){std::sort(z,z+n);double c=0;int m=n-1;for(int i=0;i<n;i++){c+=w[z[i].second];if(c>=total*.5*(1-1e-12)){m=i;break;}}b=std::max(bmin,z[m].first);}
 double g=0,loss=0,s=0,tw=0,td=0;
 for(int i=0;i<n;i++){double v=t[i]-a*d[i]-b;loss+=w[i]*std::abs(v);if(v>0){g-=w[i]*d[i];s+=w[i];}else if(v<0){g+=w[i]*d[i];s-=w[i];}else{tw+=w[i];td+=w[i]*d[i];}}
 if(!fixedzero&&tw>0){
   // Interior: tied weight cancels the signed sum. Clipped at bmin: intercept derivative must be >=0.
   double q=b>bmin?-s/tw:(s>0?-std::min(1.0,s/tw):0.0); q=std::max(-1.0,std::min(1.0,q)); g-=q*td;
 }
 return {loss,b,g};
}
Fit solve(const double*t,const double*d,const double*w,int n,double lo,double hi,double bmin,bool fixedzero,double cutoff){
 Fit f; auto test=[&](double a){auto e=w?evaluate_w(t,d,w,n,a,bmin,fixedzero):evaluate(t,d,n,a,bmin,fixedzero);if(e.loss<f.loss)f={e.loss,a,e.b};return e;};
 double l=lo,h=hi; // use tangent lower bounds and convexity to restrict interval
 for(int q=0;q<14;q++){
   double a=(l+h)*.5;auto e=test(a);
   double bound=e.loss+std::min(e.g*(l-a),e.g*(h-a));
   if(bound>cutoff+1e-6)return Fit{};
   if(e.g==0)return f;
   if(e.g>0)h=a;else l=a;
 }
 test(l);test(h);
 for(int i=0;i<n;i++){
   if(std::abs(d[i])>1e-12){double a=(t[i]-bmin)/d[i];if(a>=l&&a<=h)test(a);}
   if(!fixedzero)for(int j=0;j<i;j++){double den=d[i]-d[j];if(std::abs(den)>1e-12){double a=(t[i]-t[j])/den;if(a>=l&&a<=h)test(a);}}
 }
 return f;
}
extern "C" void allfits(const double*t,const double*D,const double*w,int n,int m,int k,const int*comb,int count,double lo,double hi,double bmin,int fixedzero,int screening,double*out,int*sites){
 Fit best;double d[64];
 // seed first with each of the most promising configurations (order supplied externally).
 for(int c=0;c<count;c++){
   const int*s=comb+c*k;for(int i=0;i<n;i++){d[i]=D[i*m+s[0]];for(int j=1;j<k;j++)d[i]=std::min(d[i],D[i*m+s[j]]);}
   Fit f=solve(t,d,w,n,lo,hi,bmin,fixedzero,screening?best.loss:INFINITY);
   if(f.loss<best.loss-1e-8){best=f;for(int j=0;j<k;j++)sites[j]=s[j];}
 }
 out[0]=best.loss;out[1]=best.a;out[2]=best.b;
}
