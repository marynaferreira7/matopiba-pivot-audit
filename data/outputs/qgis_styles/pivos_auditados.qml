<!DOCTYPE qgis PUBLIC 'http://mrcc.com/qgis.dtd' 'SYSTEM'>
<qgis version="3.34.0" styleCategories="Symbology">
  <renderer-v2 type="categorizedSymbol" attr="status_auditoria" symbollevels="0" enableorderby="0">
    <categories>
      <category value="REGULAR_DIRETO" label="Regular Direto (&lt;= 500 m, vigente)" symbol="0" render="true"/>
      <category value="REGULAR_ADUCAO_MESMO_CAR" label="Regular Adução Mesmo CAR (outorga vigente na fazenda)" symbol="1" render="true"/>
      <category value="POSSIVEL_ADUCAO_CURTA" label="Possível Adução Curta (500 m - 2 km, vigente)" symbol="2" render="true"/>
      <category value="POSSIVEL_ADUCAO_LONGA" label="Possível Adução Longa (2 km - 5 km, vigente)" symbol="3" render="true"/>
      <category value="OUTORGA_VENCIDA_PROXIMA" label="Outorga Vencida Próxima (&lt;= 3 km, sem vigente em 5 km)" symbol="4" render="true"/>
      <category value="FORTE_INDICIO_SEM_OUTORGA" label="Forte Indício Sem Outorga (&gt; 5 km e sem outorga no CAR)" symbol="5" render="true"/>
    </categories>
    <symbols>
      <symbol type="fill" name="0" alpha="0.70"><layer class="SimpleFill" pass="0" enabled="1">
        <Option type="Map">
          <Option name="color" type="QString" value="16,185,129,120"/>
          <Option name="outline_color" type="QString" value="5,150,105,255"/>
          <Option name="outline_width" type="QString" value="0.5"/>
        </Option></layer></symbol>
      <symbol type="fill" name="1" alpha="0.72"><layer class="SimpleFill" pass="0" enabled="1">
        <Option type="Map">
          <Option name="color" type="QString" value="0,204,153,130"/>
          <Option name="outline_color" type="QString" value="0,153,115,255"/>
          <Option name="outline_width" type="QString" value="0.55"/>
        </Option></layer></symbol>
      <symbol type="fill" name="2" alpha="0.70"><layer class="SimpleFill" pass="0" enabled="1">
        <Option type="Map">
          <Option name="color" type="QString" value="56,189,248,120"/>
          <Option name="outline_color" type="QString" value="2,132,199,255"/>
          <Option name="outline_width" type="QString" value="0.5"/>
        </Option></layer></symbol>
      <symbol type="fill" name="3" alpha="0.75"><layer class="SimpleFill" pass="0" enabled="1">
        <Option type="Map">
          <Option name="color" type="QString" value="245,158,11,130"/>
          <Option name="outline_color" type="QString" value="217,119,6,255"/>
          <Option name="outline_width" type="QString" value="0.55"/>
        </Option></layer></symbol>
      <symbol type="fill" name="4" alpha="0.78"><layer class="SimpleFill" pass="0" enabled="1">
        <Option type="Map">
          <Option name="color" type="QString" value="147,51,234,140"/>
          <Option name="outline_color" type="QString" value="107,33,168,255"/>
          <Option name="outline_width" type="QString" value="0.65"/>
        </Option></layer></symbol>
      <symbol type="fill" name="5" alpha="0.80"><layer class="SimpleFill" pass="0" enabled="1">
        <Option type="Map">
          <Option name="color" type="QString" value="239,68,68,150"/>
          <Option name="outline_color" type="QString" value="185,28,28,255"/>
          <Option name="outline_width" type="QString" value="0.7"/>
        </Option></layer></symbol>
    </symbols>
  </renderer-v2>
</qgis>
