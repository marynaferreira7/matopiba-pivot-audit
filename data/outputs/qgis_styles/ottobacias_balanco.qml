<!DOCTYPE qgis PUBLIC 'http://mrcc.com/qgis.dtd' 'SYSTEM'>
<qgis version="3.34.0" styleCategories="Symbology">
  <renderer-v2 type="graduatedSymbol" attr="area_ativa_sem_outorga_ha" symbollevels="0" enableorderby="0">
    <ranges>
      <range lower="0" upper="0.1" label="0 ha (Sem área ativa &gt; 5 km)" symbol="0" render="true"/>
      <range lower="0.1" upper="500" label="0.1 - 500 ha (Ativos &gt; 5 km)" symbol="1" render="true"/>
      <range lower="500" upper="2000" label="500 - 2.000 ha (Ativos &gt; 5 km)" symbol="2" render="true"/>
      <range lower="2000" upper="100000" label="&gt; 2.000 ha (Crítico Ativo)" symbol="3" render="true"/>
    </ranges>
    <symbols>
      <symbol type="fill" name="0" alpha="0.35"><layer class="SimpleFill" pass="0" enabled="1">
        <Option type="Map">
          <Option name="color" type="QString" value="241,245,249,80"/>
          <Option name="outline_color" type="QString" value="100,116,139,255"/>
          <Option name="outline_width" type="QString" value="0.35"/>
        </Option></layer></symbol>
      <symbol type="fill" name="1" alpha="0.45"><layer class="SimpleFill" pass="0" enabled="1">
        <Option type="Map">
          <Option name="color" type="QString" value="254,240,138,110"/>
          <Option name="outline_color" type="QString" value="100,116,139,255"/>
          <Option name="outline_width" type="QString" value="0.4"/>
        </Option></layer></symbol>
      <symbol type="fill" name="2" alpha="0.55"><layer class="SimpleFill" pass="0" enabled="1">
        <Option type="Map">
          <Option name="color" type="QString" value="251,146,60,130"/>
          <Option name="outline_color" type="QString" value="124,45,18,255"/>
          <Option name="outline_width" type="QString" value="0.45"/>
        </Option></layer></symbol>
      <symbol type="fill" name="3" alpha="0.65"><layer class="SimpleFill" pass="0" enabled="1">
        <Option type="Map">
          <Option name="color" type="QString" value="220,38,38,150"/>
          <Option name="outline_color" type="QString" value="127,29,29,255"/>
          <Option name="outline_width" type="QString" value="0.55"/>
        </Option></layer></symbol>
    </symbols>
  </renderer-v2>
</qgis>
