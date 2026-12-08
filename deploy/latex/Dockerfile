# Minimal TeX Live image for CiteWise's sandboxed compilation (IEEE Conference, Springer LNCS, General Article).
# Template classes (IEEEtran, llncs, aliascnt) are sent with each job from app/vendor, so they are not installed here.
# Build: docker build -t citewise-latex:2026.12 deploy/latex ; then pin the resulting digest in ORCHESTRA_LATEX_IMAGE.
FROM texlive/texlive:latest-basic
RUN (tlmgr --repository https://ctan.math.illinois.edu/systems/texlive/tlnet install \
        psnfss times helvetic courier symbol zapfding cite url tools amsmath amsfonts amscls \
        graphics graphics-def epstopdf-pkg booktabs caption float hyperref oberdiek etoolbox cm-super lm ec cyrillic lh bibtex \
    || tlmgr --repository https://mirrors.ibiblio.org/CTAN/systems/texlive/tlnet install \
        psnfss times helvetic courier symbol zapfding cite url tools amsmath amsfonts amscls \
        graphics graphics-def epstopdf-pkg booktabs caption float hyperref oberdiek etoolbox cm-super lm ec cyrillic lh bibtex) \
    && tlmgr path add \
    && rm -rf /usr/local/texlive/*/texmf-dist/doc /usr/local/texlive/*/texmf-dist/source /usr/local/texlive/*/tlpkg/backups \
    && mktexlsr
USER 65534:65534
